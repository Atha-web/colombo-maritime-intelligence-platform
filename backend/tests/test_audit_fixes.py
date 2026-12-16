"""Regressions for audit findings: PostgreSQL widening, stale ETA vs schedule, name matching, proxy address, sheet listing."""
from datetime import timedelta

import pytest
from sqlalchemy import inspect, select, text
from starlette.requests import Request

from app.config import get_settings
from app.db import engine, init_db
from app.middleware import client_ip
from app.models import PortCall, ScheduledCall, Vessel
from app.routers.insights import _matched_listing
from app.services import lifecycle, slpa

from .conftest import T0, make_vessel, move


def entry(name="TEST CARRIER", **kw):
    values = {"eta": None, "etb": None, "berth": None, "ref": None, "service": None} | kw
    return slpa.ProgrammeRow(vessel=name, **values)


def apply(db, rows, now=T0, source=slpa.SOURCE):
    slpa.apply_programme(db, rows, now=now, source=source)
    db.commit()


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="SQLite ignores string lengths")
def test_existing_postgres_column_is_widened(db):
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE port_calls ALTER COLUMN prediction_method TYPE VARCHAR(80)"))
    init_db()
    column = next(c for c in inspect(engine).get_columns("port_calls") if c["name"] == "prediction_method")
    assert getattr(column["type"], "length", None) is None


def test_long_sheet_values_are_cut_to_their_columns():
    row = entry(berth="B" * 99, ref="R" * 200, service="S" * 99)
    assert (len(row.berth), len(row.ref), len(row.service)) == (60, 160, 80)


@pytest.mark.parametrize("age_hours, delayed", [(0, True), (72, False)])
def test_only_a_recent_position_delays_a_scheduled_berthing(db, ingestor, age_hours, delayed):
    make_vessel(db, ingestor)
    move(db, ingestor, "636000001", 1.2, 103.8, T0 - timedelta(hours=age_hours), sog=14.0)  # off Singapore
    scheduled = T0 + timedelta(hours=12)  # reachable even from the old position at full speed (about 10 h)
    apply(db, [entry(etb=scheduled)])
    lifecycle.run_cycle(db, now=T0)
    predicted = db.scalar(select(PortCall)).berth_time_predicted
    assert (predicted > scheduled + timedelta(days=2)) if delayed else (predicted == scheduled)


def test_a_name_alone_does_not_match_a_ship(db, ingestor):
    make_vessel(db, ingestor, destination="ROTTERDAM")
    move(db, ingestor, "636000001", 52.0, 3.0, T0)
    apply(db, [entry(eta=T0 + timedelta(hours=5))])
    assert db.scalar(select(PortCall)) is None and db.scalar(select(ScheduledCall)) is not None


def test_an_earlier_name_only_match_is_undone(db, ingestor):
    make_vessel(db, ingestor, destination="ROTTERDAM")
    move(db, ingestor, "636000001", 52.0, 3.0, T0)
    v = db.scalar(select(Vessel))
    v.colombo_bound, v.colombo_bound_basis = True, f"Port schedule: {slpa.SOURCE}"
    db.add(PortCall(vessel_id=v.id, status="expected", source=slpa.SOURCE, official=True, opened_at=T0, updated_at=T0))
    db.commit()
    apply(db, [entry(eta=T0 + timedelta(hours=5))])
    assert db.scalar(select(PortCall)).status == "cancelled" and not db.scalar(select(Vessel)).colombo_bound


def test_cancelled_schedule_call_is_released_and_not_reopened(db, ingestor):
    make_vessel(db, ingestor, destination="ROTTERDAM")
    move(db, ingestor, "636000001", 6.0, 78.0, T0)  # near Colombo, so it matches
    apply(db, [entry(eta=T0 + timedelta(hours=5))])
    lifecycle.run_cycle(db, now=T0 + timedelta(hours=75))  # silent, but the sheet entry is still current
    assert db.scalar(select(PortCall)).status == "expected"
    for day in range(6, 40, 2):
        lifecycle.run_cycle(db, now=T0 + timedelta(days=day))
        db.commit()
    assert [c.status for c in db.scalars(select(PortCall))] == ["cancelled"]
    assert not db.scalar(select(Vessel)).colombo_bound


@pytest.mark.parametrize("promoted", [False, True])
def test_matched_ship_listed_at_berth_stays_on_the_sheet_list(db, ingestor, promoted):
    row = entry(listed_at_berth=T0.date())
    if promoted:  # on the sheet first, seen by AIS afterwards
        apply(db, [row], source=slpa.CICT_SOURCE)
    make_vessel(db, ingestor)
    move(db, ingestor, "636000001", 6.0, 78.0, T0)
    if promoted:
        slpa.promote_scheduled(db, now=T0)
    else:
        apply(db, [row], source=slpa.CICT_SOURCE)
    db.commit()
    call = db.scalar(select(PortCall))
    listing = _matched_listing(call, T0 + timedelta(hours=1))
    assert listing["status"] == "matched" and listing["scheduled_berth"] is None and listing["eta"] is None
    assert _matched_listing(call, T0 + timedelta(days=4)) is None
    apply(db, [entry("SOMEONE ELSE", eta=T0)], source=slpa.CICT_SOURCE)  # gone from the newer sheet
    assert db.scalar(select(PortCall)).off_sheet


def test_berth_monitor_shows_a_matched_ship_under_its_terminal(db, ingestor):
    from app.routers.insights import berth_monitor
    from app.services.ingest import utcnow

    now = utcnow()
    make_vessel(db, ingestor, now=now)
    move(db, ingestor, "636000001", 6.0, 78.0, now)
    apply(db, [entry(eta=now - timedelta(hours=2))], now=now, source=slpa.SAGT_SOURCE)
    sagt = next(t for t in berth_monitor(db)["terminals"] if t["name"] == slpa.TERMINALS["SAGT"])
    assert [x["name"] for x in sagt["listed"]] == ["TEST CARRIER"] and sagt["count"] == 0


def test_visitor_cannot_fake_the_rate_limit_address(monkeypatch):
    monkeypatch.setattr(get_settings(), "trust_proxy_headers", True)
    request = Request({"type": "http", "headers": [(b"x-forwarded-for", b"1.2.3.4, 203.0.113.9")], "client": ("127.0.0.1", 1)})
    assert client_ip(request) == "203.0.113.9"


def test_a_ship_dropped_from_its_sheet_loses_the_sheet_details(db, ingestor):
    make_vessel(db, ingestor, destination="GALLE")
    row = entry(eta=T0 + timedelta(hours=5), etb=T0 + timedelta(hours=8), berth="2MS", ref="R1")
    apply(db, [row])
    apply(db, [])  # an empty sheet (bad export) changes no visit
    assert db.scalar(select(PortCall)).official
    apply(db, [entry("SOMEONE ELSE", eta=T0)])
    call = db.scalar(select(PortCall))
    assert (call.official, call.source, call.berth_time_scheduled, call.berth_code, call.terminal_name, call.eta_reported) == (
        False, "AIS inference", None, None, None, None)
    assert not db.scalar(select(Vessel)).colombo_bound


def test_a_berthed_ship_keeps_its_details_when_dropped(db, ingestor):
    make_vessel(db, ingestor)
    apply(db, [entry(etb=T0, berth="2MS")])
    db.scalar(select(PortCall)).status = "berthed"
    db.commit()
    apply(db, [entry("SOMEONE ELSE", eta=T0)])
    assert db.scalar(select(PortCall)).berth_code == "2MS"


def test_a_failed_save_is_retried_and_does_not_block_other_sheets(db, tmp_path, monkeypatch):
    (tmp_path / "jct.csv").write_text("Date,ETA,ETB,B/No,Vessel\n2026-11-19,1200 19/11,1300 19/11,2MS,JCT SHIP\n", encoding="utf-8")
    day = T0.strftime("%d-%b-%Y").upper()
    (tmp_path / "sagt.csv").write_text(f"ETA,ATA,ATD,Ship Name\n{day} 05:00,,,SAGT SHIP\n", encoding="utf-8")
    real = slpa.apply_programme

    def flaky(db_, rows, **kw):
        if kw["source"] == slpa.SOURCE:
            raise RuntimeError("database is locked")
        return real(db_, rows, **kw)

    slpa._seen_mtime.clear()
    monkeypatch.setattr(slpa, "apply_programme", flaky)
    assert set(slpa.sync(db, watch_dir=str(tmp_path), now=T0)) == {slpa.SAGT_SOURCE}
    monkeypatch.setattr(slpa, "apply_programme", real)
    assert set(slpa.sync(db, watch_dir=str(tmp_path), now=T0)) == {slpa.SOURCE}  # same file, retried
    assert {s.name_norm for s in db.scalars(select(ScheduledCall))} == {"JCT SHIP", "SAGT SHIP"}


def test_search_finds_a_ship_that_is_only_on_a_sheet(db):
    from fastapi.testclient import TestClient

    from app.main import app

    apply(db, [entry("BAI CHAY BRIDGE", etb=T0, berth="CICT-01")], source=slpa.CICT_SOURCE)
    client = TestClient(app)
    body = client.get("/api/v1/search?q=chay bridge").json()
    assert (body["count"], body["note"]) == (0, None)
    assert [(s["name"], s["berth_code"], s["label"]) for s in body["scheduled"]] == [("BAI CHAY BRIDGE", "CICT-01", "OFFICIAL PORT DATA")]
    missing = client.get("/api/v1/search?q=9463346").json()
    assert missing["scheduled"] == [] and "by name only" in missing["note"]


def test_an_accepted_match_survives_reimport_after_the_position_ages(db, ingestor):
    make_vessel(db, ingestor, destination="SINGAPORE")
    move(db, ingestor, "636000001", 6.0, 78.0, T0)  # matched by nearness alone
    sheet = [entry(etb=T0 + timedelta(days=5))]
    apply(db, sheet)
    apply(db, sheet, now=T0 + timedelta(days=4))
    call = db.scalar(select(PortCall))
    assert (call.status, call.off_sheet) == ("expected", False)
    assert db.scalar(select(ScheduledCall)) is None


def test_an_old_position_still_limits_how_soon_a_ship_can_berth(db, ingestor):
    make_vessel(db, ingestor)
    move(db, ingestor, "636000001", -34.8, 19.9, T0 - timedelta(minutes=61), sog=18.0)  # about 4400 nm away
    apply(db, [entry(etb=T0 + timedelta(hours=3))])
    lifecycle.run_cycle(db, now=T0)
    call = db.scalar(select(PortCall))
    floor = T0 + timedelta(days=9)  # 4400 nm at 20 kn
    assert call.berth_time_predicted > floor and call.berth_time_lower > floor
    assert call.eta_predicted is None or call.eta_predicted <= call.berth_time_predicted


def test_an_old_estimate_that_contradicts_the_berthing_is_hidden_everywhere(db, ingestor):
    from app.routers.vessels import vessel_detail
    from app.services.ingest import utcnow

    now = utcnow()
    make_vessel(db, ingestor, now=now)
    move(db, ingestor, "636000001", 1.2, 103.8, now - timedelta(days=5), sog=6.0)  # slow and 5 days old
    apply(db, [entry(etb=now + timedelta(hours=3))], now=now)
    lifecycle.run_cycle(db, now=now)
    db.commit()
    assert db.scalar(select(PortCall)).eta_predicted is None
    assert vessel_detail("636000001", db).eta["available"] is False


@pytest.mark.parametrize("matched", [False, True])
def test_at_berth_expires_from_the_sheet_date_not_the_import(db, ingestor, matched):
    row = entry(listed_at_berth=T0.date())
    if matched:
        make_vessel(db, ingestor)
        move(db, ingestor, "636000001", 6.0, 78.0, T0)
    later = T0 + timedelta(days=2)  # an already two-day-old sheet is imported (or re-imported after a restart)
    apply(db, [row], now=later, source=slpa.CICT_SOURCE)
    if matched:
        call = db.scalar(select(PortCall))
        assert _matched_listing(call, later) and _matched_listing(call, T0 + timedelta(days=3, hours=1)) is None
    else:
        slpa.promote_scheduled(db, now=later)
        assert db.scalar(select(ScheduledCall)) is not None
        slpa.promote_scheduled(db, now=T0 + timedelta(days=3, hours=1))
        db.flush()
        assert db.scalar(select(ScheduledCall)) is None


def test_closing_live_connections_frees_the_slots_at_once():
    import asyncio

    from app.routers import system

    class Viewer:
        client = type("C", (), {"host": "203.0.113.7"})()
        headers: dict = {}
        accepted = False

        async def accept(self):
            self.accepted = True

        async def close(self, code):
            pass

        async def send_text(self, text):
            pass

        async def receive(self):
            return {"type": "websocket.disconnect"}

    async def reload_nine_times():
        viewers = [Viewer() for _ in range(system.MAX_WS_PER_IP + 1)]
        for viewer in viewers:
            await asyncio.wait_for(system.vessel_stream(viewer), timeout=5)  # far less than the push interval
        return viewers

    assert all(v.accepted for v in asyncio.run(reload_nine_times()))
    assert system._ws_by_ip["203.0.113.7"] == 0


def test_an_overdue_unheard_ship_gets_no_sliding_berthing_time(db, ingestor):
    from app.services.presenters import port_call_out

    make_vessel(db, ingestor)
    move(db, ingestor, "636000001", 1.18, 103.8, T0 - timedelta(days=4), sog=6.4)
    apply(db, [entry(etb=T0)], now=T0 - timedelta(hours=1))
    lifecycle.run_cycle(db, now=T0 - timedelta(hours=1))
    call = db.scalar(select(PortCall))
    assert call.berth_time_predicted is not None and call.departure_predicted is not None
    for hours in (1, 6, 24):
        now = T0 + timedelta(hours=hours)
        lifecycle.run_cycle(db, now=now)
        out = port_call_out(call, now, detail=True)
        assert out.berth_overdue and out.berth is None and out.departure is None and out.eta is None
        assert out.berth_delay_minutes is None and out.prediction_method is None
        assert next(s for s in out.timeline if s.key == "berth").note == "Overdue, awaiting confirmation"


def test_a_late_ship_that_is_still_being_heard_keeps_an_estimate(db, ingestor):
    from app.services.presenters import port_call_out

    make_vessel(db, ingestor)
    move(db, ingestor, "636000001", 6.0, 78.9, T0, sog=12.0)
    apply(db, [entry(etb=T0 - timedelta(hours=2))])
    lifecycle.run_cycle(db, now=T0)
    out = port_call_out(db.scalar(select(PortCall)), T0)
    assert not out.berth_overdue and out.berth.at > T0


def test_the_speed_window_covers_three_hours_of_frequent_reports(db, ingestor):
    from app.services.eta_service import recent_speeds

    make_vessel(db, ingestor)
    for minute in range(170, -1, -1):
        move(db, ingestor, "636000001", 7.0, 78.5 + (170 - minute) * 0.002, T0 - timedelta(minutes=minute),
             sog=12.0 if minute > 60 else 6.0)
    speeds = recent_speeds(db, db.scalar(select(Vessel)), T0)
    assert len(speeds) == 171 and 12.0 in speeds
