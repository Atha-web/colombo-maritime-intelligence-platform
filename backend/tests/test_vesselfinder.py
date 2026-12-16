from datetime import timedelta

import pytest
from sqlalchemy import select

from app.models import Vessel
from app.providers import vesselfinder as vf
from app.services.feed import FeedWriter
from app.services.ingest import PositionUpdate, StaticUpdate

from .conftest import T0, make_vessel, move

AIS = {"MMSI": 563166100, "TIMESTAMP": "2026-11-22 20:00:00 UTC", "LATITUDE": -34.5, "LONGITUDE": 25.1, "COURSE": 92.0, "SPEED": 18.4,
       "HEADING": 91, "NAVSTAT": 0, "IMO": 9000001, "NAME": "EVER ATOP", "CALLSIGN": "9V1", "TYPE": 70, "A": 200, "B": 100, "C": 20,
       "D": 20, "DRAUGHT": 11.5, "DESTINATION": "", "ETA": "2026-11-30 08:00:00", "SRC": "SAT"}


def test_parse_reads_units_labels_the_source_and_keeps_empty_destination_out():
    out = vf.parse_vessels([{"AIS": AIS}, {"AIS": {"MMSI": 1}}])
    pos = [u for u in out if isinstance(u, PositionUpdate)]
    st = [u for u in out if isinstance(u, StaticUpdate)]
    assert len(pos) == 1 and pos[0].source == "VesselFinder satellite" and pos[0].sog == 18.4 and pos[0].observed_at.tzinfo
    assert st[0].ship_type is None                                # VesselFinder TYPE is not trusted
    assert st[0].imo == "9000001" and st[0].length_m == 300 and st[0].beam_m == 40 and st[0].destination is None and st[0].eta.tzinfo


def test_credits_follow_the_source_field():
    assert vf.credits_for([{"SRC": "TER"}, {"SRC": "SAT"}, {}], 10) == 21


def test_poll_pays_actual_credits_and_caps_ships_to_the_budget(db):
    seen = []

    def fake(key, mmsis, interval):
        seen.append((mmsis, interval))
        return [{"AIS": AIS}]

    w = FeedWriter(vf.SOURCE, vf.KIND)
    assert vf.poll_once(w, "k", ["1", "2", "3"], 10, budget_left=25, interval=1620, now=T0, fetcher=fake) == 2
    assert seen == [(["1", "2"], 1620)]                                  # 25 credits pay for two satellite records at 10
    assert vf.credits_used(T0) == 10 and vf.credits_used(T0 + timedelta(days=40)) == 0
    assert vf.poll_once(w, "k", ["1"], 10, budget_left=9, interval=1620, now=T0, fetcher=fake) == 0 and len(seen) == 1   # nothing affordable: no HTTP call


def test_error_object_and_unreadable_records_raise(db):
    w = FeedWriter(vf.SOURCE, vf.KIND)
    with pytest.raises(ValueError, match="VesselFinder error"):
        vf.poll_once(w, "k", ["1"], 10, 100, 1620, now=T0, fetcher=lambda *a: {"error": "invalid key"})
    with pytest.raises(ValueError, match="none were readable"):
        vf.poll_once(w, "k", ["1"], 10, 100, 1620, now=T0, fetcher=lambda *a: [{"AIS": {"FOO": 1}}])


def test_only_stale_colombo_bound_ships_are_asked_for(db, ingestor):
    make_vessel(db, ingestor, mmsi="636000001", name="STALE ONE")
    make_vessel(db, ingestor, mmsi="636000002", name="FRESH ONE")
    make_vessel(db, ingestor, mmsi="636000003", name="NOT BOUND", destination="SINGAPORE")
    move(db, ingestor, "636000001", -30, 20, T0 - timedelta(hours=48))
    move(db, ingestor, "636000002", -30, 20, T0 - timedelta(minutes=5))
    move(db, ingestor, "636000003", -30, 20, T0 - timedelta(hours=48))
    assert vf.targets(T0, 180, 15) == ["636000001"]
    assert db.scalar(select(Vessel).where(Vessel.mmsi == "636000003")).colombo_bound is False
