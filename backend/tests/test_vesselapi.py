from datetime import timedelta

import pytest
from sqlalchemy import select

from app.models import DataSource, Vessel
from app.providers import vesselapi
from app.services.feed import FeedWriter
from app.services.ingest import PositionUpdate, StaticUpdate

from .conftest import T0

PAYLOAD = {"nextToken": "", "vessels": [
    {"mmsi": 636000321, "imo": 9074729, "vessel_name": "TEST CARRIER ", "latitude": 6.95, "longitude": 79.85,
     "timestamp": "2026-11-19T05:58:00Z", "sog": 0.1, "cog": 90.0, "heading": 511, "nav_status": 1, "suspected_glitch": False},
    {"mmsi": 636000322, "latitude": 6.9, "longitude": 79.8, "timestamp": "2026-11-19T05:58:00Z", "suspected_glitch": True},
    {"mmsi": 0, "latitude": 6.9, "longitude": 79.8, "timestamp": "2026-11-19T05:58:00Z"},
]}


def test_bbox_validation():
    assert vesselapi.parse_bbox("79.2,6.2,80.4,7.7") == (79.2, 6.2, 80.4, 7.7)
    for bad in ("79.2,6.2,80.4", "80,6,79,7", "70,0,80,10"):
        with pytest.raises(ValueError):
            vesselapi.parse_bbox(bad)


def test_parse_drops_glitches_and_bad_rows():
    out = vesselapi.parse_positions(PAYLOAD)
    pos = [u for u in out if isinstance(u, PositionUpdate)]
    assert [p.mmsi for p in pos] == ["636000321"] and pos[0].name == "TEST CARRIER" and pos[0].observed_at.tzinfo
    static = [u for u in out if isinstance(u, StaticUpdate)]
    assert static[0].imo == "9074729"


def test_poll_counts_calls_and_feeds_the_writer(db):
    pages = [dict(PAYLOAD, nextToken="abc"), {"vessels": []}]
    calls = []

    def fake_fetch(key, bbox, now, token=None):
        calls.append(token)
        return pages[len(calls) - 1]

    writer = FeedWriter(vesselapi.SOURCE, vesselapi.KIND)
    n = vesselapi.poll_once(writer, "k", (79.2, 6.2, 80.4, 7.7), max_pages=3, now=T0, fetch=fake_fetch)
    assert n == 2 and calls == [None, "abc"]                 # followed the token, stopped when it ran out
    assert vesselapi.calls_used(T0) == 2
    writer.flush()
    assert db.scalar(select(Vessel).where(Vessel.mmsi == "636000321")).imo == "9074729"
    assert vesselapi.calls_used(T0 + timedelta(days=40)) == 0  # the budget counter resets in a new month
    assert db.get(DataSource, vesselapi.SOURCE) is not None


def test_a_restart_waits_out_the_interval_since_the_last_call(db):
    interval = 310 * 60
    assert vesselapi.seconds_until_due(interval, T0) == 0  # never polled
    vesselapi._spend(1, T0)  # counted even if the request then fails
    assert vesselapi.seconds_until_due(interval, T0 + timedelta(minutes=10)) == 300 * 60
    assert vesselapi.seconds_until_due(interval, T0 + timedelta(minutes=311)) == 0
    assert vesselapi.seconds_until_due(interval, T0 - timedelta(days=1)) == interval  # a clock set back never waits longer
