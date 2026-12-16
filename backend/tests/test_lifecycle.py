"""End-to-end port-call scenarios driven by scripted AIS positions."""
from datetime import timedelta

from sqlalchemy import select

from app.models import PortCall, Prediction
from app.services import lifecycle

from .conftest import T0, make_vessel, move

M = "636000001"
FAR = (5.0, 90.0)          # ~600 nm east of Colombo
APPROACH = (7.20, 79.90)   # inside the 25 nm approach zone
ANCHOR = (6.95, 79.78)     # approximate anchorage
BERTH = (6.95, 79.845)     # approximate harbour
OUT = (6.95, 79.30)        # beyond 25 nm to the west


def step(db, ingestor, minutes, pos, sog, nav=0):
    t = T0 + timedelta(minutes=minutes)
    move(db, ingestor, M, *pos, t, sog=sog, nav=nav)
    lifecycle.run_cycle(db, now=t)
    db.commit()
    return t


def call(db) -> PortCall:
    return db.scalars(select(PortCall).order_by(PortCall.id.desc())).first()


def test_full_port_call_lifecycle(db, ingestor):
    make_vessel(db, ingestor)

    step(db, ingestor, 0, FAR, 14)
    c = call(db)
    assert c.status == "expected" and c.eta_predicted and c.berth_time_predicted and c.departure_predicted
    assert c.eta_lower < c.eta_predicted < c.eta_upper
    assert c.eta_predicted < c.berth_time_predicted < c.departure_predicted  # ordering of the three predictions
    assert "generic prior" in c.prediction_method

    step(db, ingestor, 60, APPROACH, 12)
    assert call(db).status == "approaching"

    t = step(db, ingestor, 120, ANCHOR, 0.2, nav=1)  # AIS status 'at anchor' corroborates immediately
    c = call(db)
    assert c.status == "anchorage" and c.arrival_actual and c.anchorage_entry_actual == t
    assert c.eta_predicted is None  # an actual replaces the prediction
    assert c.berth_time_predicted > t

    t = step(db, ingestor, 400, BERTH, 0.0, nav=5)
    c = call(db)
    assert c.status == "berthed" and c.berth_time_actual == t
    assert c.berth_time_predicted is None            # the actual berthing time replaces the prediction
    assert c.departure_predicted > t and c.departure_lower < c.departure_predicted < c.departure_upper

    step(db, ingestor, 900, (6.95, 79.70), 8)            # left the harbour polygon
    c = call(db)
    assert c.status == "departing" and c.departure_actual is not None
    assert c.departure_actual <= T0 + timedelta(minutes=900)

    t = step(db, ingestor, 960, OUT, 14)
    c = call(db)
    assert c.status == "departed" and c.port_exit_actual == t and c.closed_at

    events = [e.event_type for e in c.events]
    assert events == ["port_approach", "port_arrival", "anchorage_arrival", "berthed", "last_line", "port_exit"]
    assert all(e.inferred and e.source == "AIS inference" for e in c.events)
    assert db.scalars(select(Prediction).where(Prediction.kind == "eta")).first() is not None


def test_dwell_required_without_ais_status(db, ingestor):
    make_vessel(db, ingestor)
    step(db, ingestor, 0, APPROACH, 10)
    first = step(db, ingestor, 10, ANCHOR, 0.3)          # stationary, but no nav status: not yet anchored
    assert call(db).status == "approaching"
    step(db, ingestor, 15, ANCHOR, 0.3)
    assert call(db).status == "approaching"              # only 5 minutes
    step(db, ingestor, 25, ANCHOR, 0.3)                  # 15 minutes stationary > 10 minute dwell
    c = call(db)
    assert c.status == "anchorage" and c.anchorage_entry_actual == first  # backdated to when it stopped


def test_movement_inside_anchorage_resets_dwell(db, ingestor):
    make_vessel(db, ingestor)
    step(db, ingestor, 0, APPROACH, 10)
    step(db, ingestor, 10, ANCHOR, 0.3)
    step(db, ingestor, 15, ANCHOR, 6.0)                  # moving again
    step(db, ingestor, 20, ANCHOR, 0.3)
    step(db, ingestor, 25, ANCHOR, 0.3)
    assert call(db).status == "approaching"              # the clock restarted at minute 20


def test_vessel_not_bound_for_colombo_gets_no_call(db, ingestor):
    make_vessel(db, ingestor, destination="SINGAPORE")
    step(db, ingestor, 0, APPROACH, 14)                  # passing through the approach zone under way
    assert call(db) is None


def test_parked_vessel_without_destination_still_tracked(db, ingestor):
    make_vessel(db, ingestor, destination="")
    step(db, ingestor, 0, BERTH, 0.0, nav=5)
    c = call(db)
    assert c.status == "berthed" and c.source == "AIS inference"
    assert any("first observed" in (e.detail or "") for e in c.events)  # honest about lower-bound times


def test_call_cancelled_when_destination_changes(db, ingestor):
    from app.services.ingest import StaticUpdate
    make_vessel(db, ingestor)
    step(db, ingestor, 0, FAR, 14)
    assert call(db).status == "expected"
    ingestor.apply_static(db, [StaticUpdate(mmsi=M, source="t", destination="DUBAI")], now=T0 + timedelta(minutes=30))
    db.commit()
    step(db, ingestor, 60, FAR, 14)
    c = call(db)
    assert c.status == "cancelled" and c.eta_predicted is None


def test_stale_colombo_destination_does_not_reopen_a_finished_call(db, ingestor):
    make_vessel(db, ingestor)
    step(db, ingestor, 0, ANCHOR, 0.2, nav=1)
    step(db, ingestor, 60, BERTH, 0.0, nav=5)
    step(db, ingestor, 600, (6.95, 79.70), 8)
    step(db, ingestor, 660, OUT, 14)
    assert call(db).status == "departed"
    step(db, ingestor, 720, (6.95, 79.1), 14)            # still broadcasting "COLOMBO", already gone
    assert db.scalars(select(PortCall)).all().__len__() == 1


def test_contact_loss_cancels_stale_expected_call_near_the_port(db, ingestor):
    make_vessel(db, ingestor)
    step(db, ingestor, 0, (8.5, 79.6), 14)                  # ~100 nm out: silence is suspicious
    lifecycle.run_cycle(db, now=T0 + timedelta(hours=80))
    db.commit()
    assert call(db).status == "cancelled"


def test_far_ship_in_a_coverage_gap_is_not_cancelled_until_ten_days(db, ingestor):
    make_vessel(db, ingestor)
    step(db, ingestor, 0, FAR, 14)                          # ~600 nm out
    lifecycle.run_cycle(db, now=T0 + timedelta(hours=80))
    db.commit()
    assert call(db).status == "expected"
    lifecycle.run_cycle(db, now=T0 + timedelta(days=11))
    db.commit()
    assert call(db).status == "cancelled"


def test_observed_durations_replace_priors_after_enough_calls(db, ingestor):
    from app.services.durations import MIN_SAMPLES, expected_stay, expected_wait
    assert not expected_wait(db, "cargo").observed
    from app.models import Vessel
    for i in range(MIN_SAMPLES):
        v = Vessel(mmsi=f"63600100{i}", name=f"V{i}", name_norm=f"V{i}", category="cargo", is_commercial=True,
                   created_at=T0, updated_at=T0)
        db.add(v)
        db.flush()
        db.add(PortCall(vessel_id=v.id, status="departed", opened_at=T0, updated_at=T0, arrival_actual=T0,
                        berth_time_actual=T0 + timedelta(hours=4), departure_actual=T0 + timedelta(hours=20)))
    db.commit()
    wait, stay = expected_wait(db, "cargo"), expected_stay(db, "cargo")
    assert wait.observed and round(wait.hours) == 4
    assert stay.observed and round(stay.hours) == 16
    assert "observed" in wait.basis


def test_departed_scheduled_ship_is_not_reopened_after_the_guard(db, ingestor):
    from app.models import Vessel
    make_vessel(db, ingestor)
    step(db, ingestor, 0, ANCHOR, 0.2, nav=1)
    step(db, ingestor, 60, BERTH, 0.0, nav=5)
    v = db.scalar(select(Vessel))
    v.colombo_bound, v.colombo_bound_basis = True, "Port schedule: SLPA Berthing Programme"
    db.commit()
    step(db, ingestor, 600, (6.95, 79.70), 8)
    step(db, ingestor, 660, OUT, 14)
    assert call(db).status == "departed" and db.scalar(select(Vessel)).colombo_bound is False
    step(db, ingestor, 660 + 80 * 60, (6.95, 79.1), 14)   # well past the 72 h reopen guard
    assert len(db.scalars(select(PortCall)).all()) == 1


def test_prune_drops_old_positions_and_silent_vessels_but_keeps_ships_with_calls(db, ingestor):
    from app.models import Position, Vessel
    for mmsi in ("636000001", "636000002", "636000003"):
        make_vessel(db, ingestor, mmsi=mmsi, name=f"SHIP {mmsi[-1]}")
        move(db, ingestor, mmsi, 6.95, 79.78, T0, sog=0.2, nav=1)
    lifecycle.run_cycle(db, now=T0)                       # all three get a call...
    db.query(PortCall).filter(PortCall.vessel_id != db.scalar(select(Vessel.id).where(Vessel.mmsi == "636000001"))).delete()
    db.commit()                                           # ...but only ship 1 keeps it
    removed = lifecycle.prune(db, now=T0 + timedelta(days=60))
    db.commit()
    assert [v.mmsi for v in db.scalars(select(Vessel))] == ["636000001"]
    assert removed >= 4 and db.scalar(select(Position)) is None
