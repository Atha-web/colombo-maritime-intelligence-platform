from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import create_app
from app.services import lifecycle

from .conftest import make_vessel, move

from app.services.ingest import utcnow


@pytest.fixture()
def client(db):
    return TestClient(create_app())


@pytest.fixture()
def fleet(db, ingestor):
    """A few real-looking vessels in different stages, timestamped 'now' so they are visible."""
    now = utcnow()
    make_vessel(db, ingestor, "636000001", "ALPHA CARRIER", 70, "COLOMBO", imo="9074729", now=now)
    make_vessel(db, ingestor, "636000002", "BRAVO TANKER", 80, "LKCMB", now=now)
    make_vessel(db, ingestor, "636000003", "CHARLIE YACHT", 37, "COLOMBO", now=now)   # unclassified/non-commercial
    move(db, ingestor, "636000001", 7.5, 76.0, now - timedelta(seconds=30), sog=14.0)
    move(db, ingestor, "636000002", 6.95, 79.845, now - timedelta(seconds=30), sog=0.0, nav=5)
    move(db, ingestor, "636000003", 7.4, 77.0, now - timedelta(seconds=30), sog=6.0)
    lifecycle.run_cycle(db, now=now)
    db.commit()


def test_health_ready_and_meta(client):
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/ready").json()["database"] == "ok"
    meta = client.get("/api/v1/meta").json()
    assert meta["feed_mode"] == "none"
    assert set(meta["labels"]) == {"ais", "official", "inferred", "estimate"}
    assert "navigation" in meta["disclaimer"].lower()


def test_security_headers_and_caching(client):
    r = client.get("/api/v1/meta")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert "max-age" in r.headers["cache-control"]


def test_search_by_name_imo_and_mmsi(client, fleet):
    by_name = client.get("/api/v1/search", params={"q": "alpha"}).json()
    assert by_name["kind"] == "name" and by_name["count"] == 1 and by_name["results"][0]["name"] == "ALPHA CARRIER"
    by_imo = client.get("/api/v1/search", params={"q": "9074729"}).json()
    assert by_imo["kind"] == "imo" and by_imo["results"][0]["mmsi"] == "636000001"
    by_mmsi = client.get("/api/v1/search", params={"q": "636000002"}).json()
    assert by_mmsi["kind"] == "mmsi" and by_mmsi["results"][0]["name"] == "BRAVO TANKER"
    assert by_name["results"][0]["position"]["label"] == "AIS REPORTED"


def test_search_matches_words_in_any_order(client, fleet):
    assert client.get("/api/v1/search", params={"q": "carrier alpha"}).json()["count"] == 1
    assert client.get("/api/v1/search", params={"q": "alpha tanker"}).json()["count"] == 0


def test_search_hides_unclassified_vessels(client, fleet):
    assert client.get("/api/v1/search", params={"q": "yacht"}).json()["count"] == 0       # FR-006


def test_search_validation_and_no_result_message(client, fleet):
    assert client.get("/api/v1/search", params={"q": "a"}).status_code == 422
    assert client.get("/api/v1/search", params={"q": "x" * 41}).status_code == 422
    empty = client.get("/api/v1/search", params={"q": "nothing here"}).json()
    assert empty["count"] == 0 and "No vessel matched" in empty["note"]


def test_search_treats_sql_wildcards_literally(client, fleet):
    assert client.get("/api/v1/search", params={"q": "%%"}).json()["count"] == 0
    assert client.get("/api/v1/search", params={"q": "a_p"}).json()["count"] == 0


def test_vessel_detail_has_position_call_eta_and_labels(client, fleet):
    d = client.get("/api/v1/vessels/9074729").json()
    assert d["name"] == "ALPHA CARRIER" and d["colombo_bound"] and "unverified" in d["colombo_bound_basis"]
    assert d["position"]["stale"] is False and d["position"]["label"] == "AIS REPORTED"
    assert d["eta"]["available"] and d["eta"]["label"] == "PLATFORM ESTIMATE" and d["eta"]["distance_nm"] > 100
    call = d["port_call"]
    assert call["status"] == "expected" and [s["key"] for s in call["timeline"]] == [
        "approach", "arrival", "anchorage", "berth", "departure", "exit"]
    assert call["timeline"][0]["state"] == "current"
    assert call["berth"]["label"] == "PLATFORM ESTIMATE" and "generic prior" in call["berth"]["basis"]
    # same vessel by MMSI and by exact name
    assert client.get("/api/v1/vessels/636000001").json()["imo"] == "9074729"
    assert client.get("/api/v1/vessels/ALPHA CARRIER").json()["mmsi"] == "636000001"


def test_vessel_detail_berthed_vessel_has_inferred_actuals(client, fleet):
    d = client.get("/api/v1/vessels/636000002").json()
    assert d["port_call"]["status"] == "berthed"
    berth = next(s for s in d["port_call"]["timeline"] if s["key"] == "berth")
    assert berth["state"] == "done" and berth["actual_label"] == "INFERRED FROM AIS"
    assert d["eta"] is None


def test_vessel_not_found_and_bad_identifier_hints(client, fleet):
    r = client.get("/api/v1/vessels/9074720")
    assert r.status_code == 404 and "not a valid IMO" in r.json()["detail"]
    assert client.get("/api/v1/vessels/636000003").status_code == 404   # unclassified: not public
    assert client.get("/api/v1/vessels/x").status_code == 422


def test_track_returns_stored_history(client, fleet):
    d = client.get("/api/v1/vessels/636000001/track", params={"hours": 2}).json()
    assert d["count"] == 1 and d["label"] == "AIS REPORTED"
    assert client.get("/api/v1/vessels/636000001/track", params={"hours": 0}).status_code == 422


def test_port_endpoints(client, fleet):
    s = client.get("/api/v1/port/colombo/summary").json()
    assert (s["expected_arrivals"], s["at_berth"], s["tracked_vessels"]) == (1, 1, 2)
    arrivals = client.get("/api/v1/port/colombo/arrivals").json()
    assert [c["vessel"]["name"] for c in arrivals["calls"]] == ["ALPHA CARRIER"]
    assert arrivals["calls"][0]["eta"]["at"] and arrivals["calls"][0]["eta_reported"] is None
    assert [c["vessel"]["name"] for c in client.get("/api/v1/port/colombo/berths").json()["calls"]] == ["BRAVO TANKER"]
    assert client.get("/api/v1/port/colombo/anchorage").json()["count"] == 0
    dep = client.get("/api/v1/port/colombo/departures").json()
    assert dep["calls"][0]["vessel"]["name"] == "BRAVO TANKER" and dep["calls"][0]["departure"]["at"]
    sched = client.get("/api/v1/port/colombo/schedule", params={"category": "tanker"}).json()
    assert sched["count"] == 1
    assert client.get("/api/v1/port/colombo/schedule", params={"status": "bogus"}).status_code == 422


def test_map_lists_only_public_fresh_vessels(client, fleet):
    from app.routers import port
    port.map_cache._value = None  # bypass the 5 s cache between tests
    m = client.get("/api/v1/port/colombo/map").json()
    assert sorted(v["name"] for v in m["vessels"]) == ["ALPHA CARRIER", "BRAVO TANKER"]
    assert all(v["stale"] is False for v in m["vessels"])


def test_geofences_and_accuracy_endpoints(client, fleet):
    g = client.get("/api/v1/port/colombo/geofences").json()
    assert all(z["approximate"] for z in g["zones"]) and "not surveyed" in g["warning"]
    acc = client.get("/api/v1/port/colombo/accuracy").json()
    assert acc["calls_evaluated"] == 0 and set(acc["kinds"]) == {"eta", "berth", "departure"}


def test_sources_hide_error_details(client, db):
    from app.services.ingest import record_source
    record_source(db, "AISstream", "ais_stream", ok=5, error="secret-detail: key=abc", now=utcnow())
    db.commit()
    body = client.get("/api/v1/sources").json()
    src = body["sources"][0]
    assert src["name"] == "AISstream" and src["recent_error"] is True
    assert "secret" not in str(body)


def test_search_rate_limit(db, fleet, monkeypatch):
    monkeypatch.setattr(get_settings(), "search_rate_limit_per_minute", 3)
    c = TestClient(create_app())
    codes = [c.get("/api/v1/search", params={"q": "alpha"}).status_code for _ in range(5)]
    assert codes == [200, 200, 200, 429, 429]
    limited = c.get("/api/v1/search", params={"q": "alpha"})
    assert int(limited.headers["retry-after"]) >= 1
    assert c.get("/health").status_code == 200  # probes are never throttled


def test_websocket_streams_map_snapshot(client, fleet):
    from app.routers import port
    port.map_cache._value = None
    from app.routers import system
    system.ws_cache._value = None
    with client.websocket_connect("/ws/v1/vessels") as ws:
        msg = ws.receive_json()
    assert msg["type"] == "vessel_positions" and msg["count"] == 2


def test_unhandled_errors_do_not_leak_internals_in_production(db, monkeypatch):
    monkeypatch.setattr(get_settings(), "app_env", "production")
    app = create_app()

    @app.get("/boom")
    def boom():  # pragma: no cover
        raise RuntimeError("database password is hunter2")

    r = TestClient(app, raise_server_exceptions=False).get("/boom")
    assert r.status_code == 500 and "hunter2" not in r.text


def test_berth_monitor_and_analytics_shapes(client):
    from app.services.slpa import TERMINALS

    for path in ("/api/v1/port/colombo/berth-monitor", "/api/v1/port/colombo/analytics"):
        body = client.get(path).json()
        assert {"as_of", "data_age_seconds", "sources"} <= body.keys()
    bm = client.get("/api/v1/port/colombo/berth-monitor").json()
    assert [t["name"] for t in bm["terminals"]] == list(TERMINALS.values()) and bm["upcoming"] == []
    assert all(t["count"] == 0 for t in bm["terminals"])
    an = client.get("/api/v1/port/colombo/analytics?days=3").json()
    assert len(an["daily"]) == 3 and "accuracy" in an and "limitations" in an


def test_search_finds_unclassified_ships_and_explains_empty_results(client, db, ingestor):
    from .conftest import T0, move
    ingestor.apply_static(db, [__import__("app.services.ingest", fromlist=["StaticUpdate"]).StaticUpdate(mmsi="636000011", source="t", name="MYSTERY ONE")], now=T0)
    db.commit()
    move(db, ingestor, "636000011", 6.9, 79.8, T0)   # no ship_type yet: not classified, but visible on the map
    hit = client.get("/api/v1/search?q=mystery").json()
    assert hit["count"] == 1 and hit["results"][0]["mmsi"] == "636000011"
    miss = client.get("/api/v1/search?q=zzzz").json()
    assert miss["count"] == 0 and "seen 1 vessel" in miss["note"] and "IMO or MMSI" in miss["note"]


def test_map_keeps_colombo_bound_ships_through_a_coverage_gap(client, db, ingestor):
    from datetime import timedelta

    from app.deps import GAP_MAX_AGE
    from app.services.ingest import StaticUpdate, utcnow

    from .conftest import move
    now = utcnow()
    for mmsi, dest in (("636000051", "COLOMBO"), ("636000052", "SINGAPORE")):
        ingestor.apply_static(db, [StaticUpdate(mmsi=mmsi, source="t", name="V" + mmsi, ship_type=70, destination=dest)], now=now)
    db.commit()
    seen = now - timedelta(days=3)
    for mmsi in ("636000051", "636000052"):
        move(db, ingestor, mmsi, -20.0, 60.0, seen)
    from app.routers import port
    port.map_cache._value = None                                   # bypass the 5 s snapshot cache
    mmsis = {v["mmsi"] for v in client.get("/api/v1/port/colombo/map").json()["vessels"]}
    assert "636000051" in mmsis and "636000052" not in mmsis      # bound ship kept; other ship aged out
    assert GAP_MAX_AGE.days == 10


def test_scheduled_endpoint(client, db):
    from app.services.slpa import apply_programme, parse_programme

    from .test_slpa import CSV
    from .conftest import T0
    apply_programme(db, parse_programme(CSV), now=T0)
    db.commit()
    body = client.get("/api/v1/port/colombo/scheduled").json()
    assert body["count"] == 2 and body["ships"][0]["status"] == "awaiting_ais" and {"as_of", "sources"} <= body.keys()


def test_berth_monitor_lists_awaiting_ais_ships_in_the_next_48h(client, db):
    from datetime import timedelta

    from app.models import ScheduledCall
    from app.services.ingest import utcnow
    now = utcnow()
    for name, etb in (("SOON", now + timedelta(hours=5)), ("LATER", now + timedelta(hours=90)), ("LONG GONE", now - timedelta(days=2))):
        db.add(ScheduledCall(vessel_name=name, name_norm=name, etb=etb, source="SLPA Berthing Programme", updated_at=now))
    db.commit()
    body = client.get("/api/v1/port/colombo/berth-monitor").json()
    assert [s["name"] for s in body["awaiting_ais"]] == ["SOON"]
