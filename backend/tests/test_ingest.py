from datetime import timedelta

from sqlalchemy import func, select

from app.models import PortCall, Position, Vessel
from app.services.ingest import PositionUpdate, StaticUpdate
from app.services.slpa import ProgrammeRow, apply_programme

from .conftest import T0, make_vessel, move


def test_static_update_classifies_and_detects_colombo(db, ingestor):
    make_vessel(db, ingestor, imo="9074729", destination="SINGAPORE>COLOMBO")
    v = db.scalar(select(Vessel))
    assert (v.category, v.is_commercial, v.colombo_bound, v.imo) == ("cargo", True, True, "9074729")
    assert "unverified" in v.colombo_bound_basis


def test_unknown_type_is_not_commercial(db, ingestor):
    make_vessel(db, ingestor, ship_type=37, name="PLEASURE")
    assert db.scalar(select(Vessel)).is_commercial is False


def test_invalid_positions_are_rejected(db, ingestor):
    bad = [
        PositionUpdate(mmsi="123", lat=6.9, lon=79.8, observed_at=T0, source="t"),                       # bad MMSI
        PositionUpdate(mmsi="636000001", lat=95.0, lon=79.8, observed_at=T0, source="t"),                 # lat range
        PositionUpdate(mmsi="636000001", lat=0.0, lon=0.0, observed_at=T0, source="t"),                   # null island
        PositionUpdate(mmsi="636000001", lat=6.9, lon=79.8, observed_at=T0 + timedelta(hours=2), source="t"),  # future
    ]
    accepted, rejected = ingestor.apply_positions(db, bad, now=T0)
    assert (accepted, rejected) == (0, 4)
    assert db.scalar(select(func.count(Vessel.id))) == 0


def test_sentinel_values_are_cleaned(db, ingestor):
    ingestor.apply_positions(db, [PositionUpdate(mmsi="636000001", lat=6.9, lon=79.8, observed_at=T0, source="t",
                                                 sog=102.3, cog=360.0, heading=511)], now=T0)
    v = db.scalar(select(Vessel))
    assert (v.sog, v.cog, v.heading) == (None, None, None)


def test_out_of_order_and_duplicate_positions_ignored(db, ingestor):
    move(db, ingestor, "636000001", 6.0, 80.0, T0 + timedelta(minutes=5))
    move(db, ingestor, "636000001", 5.0, 79.0, T0)                       # older
    move(db, ingestor, "636000001", 7.0, 81.0, T0 + timedelta(minutes=5))  # duplicate timestamp
    v = db.scalar(select(Vessel))
    assert (v.lat, v.lon) == (6.0, 80.0)
    assert db.scalar(select(func.count(Position.id))) == 1


def test_history_writes_are_throttled_but_latest_is_always_current(db, ingestor):
    for i in range(0, 130, 10):  # a report every 10 s for just over two minutes
        move(db, ingestor, "636000001", 6.0 + i / 1000, 80.0, T0 + timedelta(seconds=i))
    v = db.scalar(select(Vessel))
    assert v.position_at == T0 + timedelta(seconds=120)
    assert db.scalar(select(func.count(Position.id))) == 3  # t=0, 60, 120


def test_schedule_binding_survives_ais_destination_updates(db, ingestor):
    make_vessel(db, ingestor, destination="SINGAPORE")
    row = ProgrammeRow(vessel="TEST CARRIER", eta=T0 + timedelta(days=1), etb=None, berth="J1", ref="REF-1", service=None)
    assert apply_programme(db, [row], now=T0).imported == 1
    db.commit()
    ingestor.apply_static(db, [StaticUpdate(mmsi="636000001", source="t", destination="SINGAPORE")], now=T0)
    v = db.scalar(select(Vessel))
    assert v.colombo_bound and v.colombo_bound_basis.startswith("Port schedule")
    call = db.scalar(select(PortCall))
    assert call.official and call.berth_code == "J1" and call.eta_reported == T0 + timedelta(days=1)


def test_scheduled_berth_time_and_delay(db, ingestor):
    from app.services.presenters import berth_delay
    make_vessel(db, ingestor, destination="SINGAPORE")
    etb = T0 + timedelta(days=1)
    apply_programme(db, [ProgrammeRow(vessel="TEST CARRIER", eta=etb - timedelta(hours=4), etb=etb, berth="J1", ref="R", service=None)], now=T0)
    db.commit()
    call = db.scalar(select(PortCall))
    assert call.berth_time_scheduled == etb
    assert berth_delay(call) == (None, None)
    call.berth_time_predicted = call.berth_time_scheduled + timedelta(minutes=90)
    assert berth_delay(call) == (90, "predicted")
    call.berth_time_actual = call.berth_time_scheduled - timedelta(minutes=10)
    assert berth_delay(call) == (-10, "actual")


def test_rejections_are_counted_by_reason(db, ingestor):
    from collections import Counter

    from app.services.ingest import record_source
    make_vessel(db, ingestor)
    move(db, ingestor, "636000001", 6.9, 79.8, T0)
    reasons: Counter = Counter()
    batch = [
        PositionUpdate(mmsi="636000001", lat=6.9, lon=79.8, observed_at=T0, source="t"),                           # not newer
        PositionUpdate(mmsi="123", lat=6.9, lon=79.8, observed_at=T0 + timedelta(minutes=1), source="t"),          # bad MMSI
        PositionUpdate(mmsi="636000001", lat=95.0, lon=79.8, observed_at=T0 + timedelta(minutes=1), source="t"),   # coordinates
        PositionUpdate(mmsi="636000001", lat=6.9, lon=79.8, observed_at=T0 + timedelta(hours=2), source="t"),      # future
    ]
    ingestor.apply_positions(db, batch, now=T0 + timedelta(minutes=2), reasons=reasons)
    assert dict(reasons) == {"duplicate_or_old": 1, "invalid_mmsi": 1, "invalid_coordinates": 1, "bad_timestamp": 1}
    record_source(db, "AISstream", "ais_stream", rejected=4, reasons=dict(reasons))
    db.flush()  # sessions run with autoflush off
    record_source(db, "AISstream", "ais_stream", rejected=1, reasons={"duplicate_or_old": 2})
    db.commit()
    from app.models import DataSource
    import json as _json
    assert _json.loads(db.get(DataSource, "AISstream").reject_reasons)["duplicate_or_old"] == 3


def test_history_is_kept_only_near_the_history_area_or_for_colombo_bound_ships(db, ingestor):
    make_vessel(db, ingestor, mmsi="636000041", destination="SINGAPORE")              # not Colombo-bound
    make_vessel(db, ingestor, mmsi="636000042", destination="COLOMBO", name="BOUND")  # Colombo-bound
    for mmsi, lat, lon in (("636000041", 51.5, 0.0), ("636000042", 51.5, 0.0), ("636000041", 6.9, 79.8)):
        move(db, ingestor, mmsi, lat, lon, T0 + timedelta(minutes=len(db.scalars(select(Position)).all()) + 1))
    vessels = {v.mmsi: v.id for v in db.scalars(select(Vessel)).all()}
    kept = [(p.vessel_id, round(p.lat)) for p in db.scalars(select(Position)).all()]
    assert (vessels["636000041"], 52) not in kept          # far-away, not bound: latest position only
    assert (vessels["636000042"], 52) in kept              # Colombo-bound: kept anywhere
    assert (vessels["636000041"], 7) in kept               # inside the history area: kept
    assert db.scalar(select(Vessel).where(Vessel.mmsi == "636000041")).lat == 6.9


def test_failed_write_keeps_the_batch_for_the_next_flush(db, monkeypatch):
    from app.providers.aisstream import SOURCE
    from app.services.feed import FeedWriter
    from app.services.ingest import Ingestor, PositionUpdate
    w = FeedWriter(SOURCE, "ais_stream")
    w.submit(PositionUpdate(mmsi="636000001", lat=6.9, lon=79.8, observed_at=T0, source=SOURCE))
    w.reject("invalid_mmsi")
    real = Ingestor.apply_positions
    monkeypatch.setattr(Ingestor, "apply_positions", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db locked")))
    try:
        w.flush()
    except RuntimeError:
        pass
    assert len(w._positions) == 1 and w.rejected == 1 and w._reasons["invalid_mmsi"] == 1   # nothing was lost
    monkeypatch.setattr(Ingestor, "apply_positions", real)
    assert w.flush()[0] == 1                                                                # and the retry writes it


def test_a_batch_that_keeps_failing_is_dropped_so_the_feed_is_not_stalled(db, monkeypatch):
    from app.providers.aisstream import SOURCE
    from app.services.feed import MAX_FLUSH_FAILURES, FeedWriter
    from app.services.ingest import Ingestor, PositionUpdate
    w = FeedWriter(SOURCE, "ais_stream")
    w.submit(PositionUpdate(mmsi="636000001", lat=6.9, lon=79.8, observed_at=T0, source=SOURCE))
    monkeypatch.setattr(Ingestor, "apply_positions", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("bad row")))
    for _ in range(MAX_FLUSH_FAILURES - 1):
        try:
            w.flush()
        except RuntimeError:
            pass
        assert len(w._positions) == 1                      # kept for a retry
    assert w.flush() == (0, 0) and len(w._positions) == 0  # the last failure drops it; no exception, queue is free again
