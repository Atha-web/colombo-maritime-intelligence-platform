from datetime import timedelta

from sqlalchemy import select

from app.models import Vessel
from app.providers import marinetraffic as mt
from app.services.feed import FeedWriter
from app.services.ingest import PositionUpdate, StaticUpdate

from .conftest import T0

ROW = {"MMSI": "538003913", "IMO": "9470959", "LAT": "37.388430", "LON": "23.871230", "SPEED": "126", "HEADING": "104",
       "COURSE": "41", "STATUS": "0", "TIMESTAMP": "2026-11-19T12:21:44.000Z", "SHIPNAME": "SUNNY STAR", "SHIPTYPE": "89",
       "CALLSIGN": "V7TZ6", "LENGTH": "184", "WIDTH": "27.43", "DRAUGHT": "95", "DESTINATION": "", "ETA": "",
       "NEXT_PORT_UNLOCODE": "LKCMB"}
BAD = [{"MMSI": "", "LAT": "1", "LON": "1", "TIMESTAMP": "2026-11-19T12:21:44.000Z"},
       {"MMSI": "538003914", "LAT": "", "LON": "1", "TIMESTAMP": "2026-11-19T12:21:44.000Z"}]
WRAPPED = {"DATA": [ROW, *BAD], "METADATA": {"CURSOR": "abcdef"}}


def test_parse_converts_units_and_drops_bad_rows():
    out = mt.parse_vessels(WRAPPED)
    pos = [u for u in out if isinstance(u, PositionUpdate)]
    st = [u for u in out if isinstance(u, StaticUpdate)]
    assert len(pos) == 1 and len(st) == 1
    assert pos[0].sog == 12.6 and pos[0].heading == 104 and pos[0].observed_at.tzinfo
    assert st[0].draught_m == 9.5 and st[0].imo == "9470959" and st[0].ship_type == 89
    assert st[0].destination == "LKCMB" and st[0].eta is None  # next-port fills an empty destination


def test_single_vessel_endpoint_returns_a_bare_list():
    assert len(mt.parse_vessels([ROW])) == 2 and mt.next_cursor([ROW]) is None


def test_area_poll_follows_the_cursor_and_counts_every_call(db):
    pages = [WRAPPED, {"DATA": [ROW], "METADATA": {"CURSOR": ""}}]
    seen = []

    def fake(key, endpoint, span, cursor, ident):
        seen.append(cursor)
        return pages[len(seen) - 1]

    writer = FeedWriter(mt.SOURCE, mt.KIND)
    assert mt.poll_once(writer, "k", "custom-area", 1440, max_pages=5, now=T0, fetcher=fake) == 4
    assert seen == [None, "abcdef"]                      # followed the cursor, stopped when it ran out
    assert mt.calls_used(T0) == 2 and mt.calls_used(T0 + timedelta(days=40)) == 0
    writer.flush()
    assert db.scalar(select(Vessel).where(Vessel.mmsi == "538003913")).name == "SUNNY STAR"


def test_budget_caps_the_pages_and_vessel_calls():
    calls = []

    def fake(key, endpoint, span, cursor, ident):
        calls.append((cursor, ident))
        return WRAPPED if endpoint != "vessel" else [ROW]

    writer = FeedWriter(mt.SOURCE, mt.KIND)
    mt.poll_once(writer, "k", "custom-area", 60, max_pages=5, budget_left=1, now=T0, fetcher=fake)
    assert len(calls) == 1                                # only one call was left in the budget
    calls.clear()
    mt.poll_once(writer, "k", "vessel", 60, idents=["9470959", "538003913", "9074729"], budget_left=2, now=T0, fetcher=fake)
    assert calls == [(None, "9470959"), (None, "538003913")]


def test_unreadable_rows_raise_instead_of_looking_connected():
    import pytest
    writer = FeedWriter(mt.SOURCE, mt.KIND)
    with pytest.raises(ValueError, match="none were readable"):
        mt.poll_once(writer, "k", "custom-area", 60, now=T0, fetcher=lambda *a: {"DATA": [{"FOO": "bar"}]})
