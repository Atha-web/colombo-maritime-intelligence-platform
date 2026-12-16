from datetime import timedelta

import pytest
from sqlalchemy import select

from app.models import PortCall, ScheduledCall, Vessel
from app.services import kpler, quota, slpa

from .conftest import T0

ETA = (T0 + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")


def payload(next_url=None, names=("KNOWN ONE", "NEW SHIP")):
    data, included = [], []
    for i, name in enumerate(names):
        data.append({"type": "call", "id": f"C{i}", "attributes": {
            "status": "future", "arrival": {"status": "PLANNED", "timestampUtc": ETA}, "departure": {"status": "PLANNED", "timestampUtc": None}},
            "relationships": {"vessel": {"data": {"type": "vessel", "id": f"V{i}"}}, "berth": {"data": {"type": "berth", "id": "B1"}},
                              "terminal": {"data": {"type": "terminal", "id": "T1"}}}})
        included.append({"type": "vessel", "id": f"V{i}", "attributes": {"name": name, "imo": "9074729" if name == "KNOWN ONE" else None}})
    included += [{"type": "berth", "id": "B1", "attributes": {"name": "JCT 2"}}, {"type": "terminal", "id": "T1", "attributes": {"name": "JCT"}}]
    return {"data": data, "included": included, "links": {"next": next_url}}


def add_vessel(db, name="KNOWN ONE", imo="9074729", mmsi="636000321"):
    v = Vessel(mmsi=mmsi, imo=imo, name=name, name_norm=name, is_commercial=True, created_at=T0, updated_at=T0, position_at=T0,
               lk_port="Galle")  # schedule name matching needs evidence besides the name
    db.add(v)
    db.flush()
    return v


def test_parse_reads_vessel_berth_and_eta():
    calls = kpler.parse_calls(payload())
    assert [c.vessel for c in calls] == ["KNOWN ONE", "NEW SHIP"]
    assert calls[0].imo == "9074729" and calls[0].berth == "JCT 2" and calls[0].terminal == "JCT" and calls[0].eta.tzinfo
    assert kpler.parse_calls({"data": [{"type": "call", "id": "X", "attributes": {}, "relationships": {}}]}) == []  # unnamed vessel


def test_known_ship_becomes_a_call_and_unknown_one_awaits_ais(db):
    add_vessel(db)
    res = kpler.apply_calls(db, kpler.parse_calls(payload()), now=T0)
    assert (res.imported, res.awaiting) == (1, 1)
    call = db.scalar(select(PortCall))
    assert call.source == kpler.SOURCE and call.eta_reported is not None and call.berth_code == "JCT 2" and not call.official
    assert db.scalar(select(Vessel)).colombo_bound is True
    s = db.scalar(select(ScheduledCall))
    assert s.vessel_name == "NEW SHIP" and s.source == kpler.SOURCE


def test_awaiting_ship_is_promoted_when_ais_reports_it(db):
    kpler.apply_calls(db, kpler.parse_calls(payload(names=("NEW SHIP",))), now=T0)
    assert db.scalar(select(ScheduledCall)) is not None
    add_vessel(db, name="NEW SHIP", imo=None, mmsi="636000999")
    assert kpler.promote_scheduled(db, now=T0) == 1
    assert db.scalar(select(ScheduledCall)) is None and db.scalar(select(PortCall)).source == kpler.SOURCE


def test_slpa_wins_over_kpler(db):
    v = add_vessel(db)
    slpa.apply_programme(db, [slpa.ProgrammeRow(vessel="KNOWN ONE", eta=T0 + timedelta(days=1), etb=T0 + timedelta(days=1, hours=2),
                                                berth="2MN", ref="R1", service=None),
                              slpa.ProgrammeRow(vessel="NEW SHIP", eta=T0 + timedelta(days=1), etb=None, berth=None, ref="R2", service=None)], now=T0)
    kpler.apply_calls(db, kpler.parse_calls(payload()), now=T0)
    call = db.scalar(select(PortCall).where(PortCall.vessel_id == v.id))
    assert call.source == slpa.SOURCE and call.official                     # not overwritten
    assert db.scalar(select(ScheduledCall)).source == slpa.SOURCE            # same name: SLPA entry kept
    # An SLPA import must not delete Kpler-only entries either.
    kpler.apply_calls(db, kpler.parse_calls(payload(names=("OTHER SHIP",))), now=T0)
    slpa.apply_programme(db, [], now=T0)
    assert [s.vessel_name for s in db.scalars(select(ScheduledCall))] == ["OTHER SHIP"]


def test_sync_follows_pages_counts_calls_and_respects_budget(db):
    urls = []

    def fake(key, url):
        urls.append(url)
        return payload("https://api.kpler.com/v1/logistics/containers/shipping/calls?page=2") if len(urls) == 1 else payload(names=("THIRD",))

    kpler.sync(db, key="k", unlocode="LKCMB", max_pages=5, monthly_budget=10, now=T0, fetch=fake)
    assert len(urls) == 2 and "filter%5Bport.unlocode%5D=LKCMB" in urls[0] and quota.used(db, kpler.SOURCE, T0) == 2
    urls.clear()
    assert kpler.sync(db, key="k", unlocode="LKCMB", max_pages=5, monthly_budget=2, now=T0, fetch=fake) is None
    assert urls == []                                                          # budget spent: no HTTP call


def test_key_is_never_sent_to_another_host():
    with pytest.raises(ValueError):
        kpler.fetch_page("secret", "https://evil.example.com/v1/logistics/containers/shipping/calls")
    with pytest.raises(ValueError):
        kpler.fetch_page("secret", "http://api.kpler.com/v1/x")


def test_kpler_matches_by_imo_not_by_a_shared_name(db):
    other = add_vessel(db, name="KNOWN ONE", imo="1111111", mmsi="636000111")   # same name, different ship
    real = add_vessel(db, name="KNOWN ONE", imo="9074729", mmsi="636000321")
    kpler.apply_calls(db, kpler.parse_calls(payload(names=("KNOWN ONE",))), now=T0)
    assert db.scalar(select(PortCall)).vessel_id == real.id and other.id != real.id


def test_unreadable_kpler_response_is_an_error_not_silence(db):
    bad = {"data": [{"type": "call", "id": "X", "attributes": {}, "relationships": {}}], "links": {}}
    with pytest.raises(ValueError, match="readable vessel"):
        kpler.sync(db, key="k", unlocode="LKCMB", max_pages=1, monthly_budget=5, now=T0, fetch=lambda key, url: bad)


def test_kpler_falls_back_to_mmsi_and_prefers_the_newest_record(db):
    old = add_vessel(db, name="OLD FLAG", imo="9074729", mmsi="636000001")
    new = add_vessel(db, name="NEW FLAG", imo="9074729", mmsi="636000002")
    old.position_at = T0 - timedelta(days=30)
    db.flush()
    call = kpler.KCall(vessel="X", imo="9074729", mmsi=None, eta=T0, etd=None, terminal=None, berth=None, call_id=None)
    assert kpler._match_vessel(db, call).id == new.id                    # two records share the IMO: the live one wins
    call = kpler.KCall(vessel="X", imo="9999990", mmsi="636000001", eta=T0, etd=None, terminal=None, berth=None, call_id=None)
    assert kpler._match_vessel(db, call).id == old.id                    # unknown IMO: the MMSI is still tried
