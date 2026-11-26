import zipfile
from datetime import date, timedelta


from sqlalchemy import select

from app.models import PortCall
from app.services import lifecycle, slpa
from app.services.slpa import apply_programme, parse_programme, parse_slpa_time

from .conftest import T0, make_vessel, move

CSV = ("Date,ETA,ETB,B/No,Vessel,DIS,LOAD,Total,LOA,Service,STATUS,REF. NO,REMARKS,ETC\n"
       "2026-11-19,1200 17/11,0005 20/11,3MS,TEST CARRIER,21,611,632,186M,ILANGA,M,REF1,,\n"
       "2026-11-19,1700 19/11,EX: CICT,2MN,NOT SEEN YET,1,1,2,100M,MALE,M,REF2,,\n")


def test_time_parsing_and_year_rollover():
    from datetime import date
    assert parse_slpa_time("0005 20/11", date(2026, 11, 19)).isoformat() == "2026-11-19T18:35:00+00:00"  # SLT -> UTC
    assert parse_slpa_time("0900 02/01", date(2026, 12, 30)).year == 2027
    assert parse_slpa_time("EX: CICT", date(2026, 11, 19)) is None


def test_html_and_csv_parse_the_same():
    html = ("<table><tr><th>Date</th><th>ETA</th><th>ETB</th><th>B/No</th><th>Vessel</th><th>REF. NO</th></tr>"
            "<tr><td>2026-11-19</td><td>1200 17/11</td><td>0005 20/11</td><td>3MS</td><td>TEST CARRIER</td><td>REF1</td></tr></table>")
    a, b = parse_programme(html)[0], parse_programme(CSV)[0]
    assert (a.vessel, a.etb, a.berth, a.ref) == (b.vessel, b.etb, b.berth, b.ref)


def test_apply_matches_by_name_and_reports_unmatched(db, ingestor):
    make_vessel(db, ingestor, destination="SINGAPORE")
    move(db, ingestor, "636000001", 6.0, 78.0, T0)
    res = apply_programme(db, parse_programme(CSV), now=T0)
    db.commit()
    assert (res.imported, res.unmatched) == (1, ["NOT SEEN YET"])
    call = db.scalar(select(PortCall))
    assert call.official and call.berth_code == "3MS" and call.terminal_name.endswith("(JCT)") and call.berth_time_scheduled is not None


def test_berth_prediction_uses_schedule_and_never_precedes_it(db, ingestor):
    make_vessel(db, ingestor, destination="SINGAPORE")
    move(db, ingestor, "636000001", 6.0, 78.0, T0)
    apply_programme(db, parse_programme(CSV), now=T0)
    db.commit()
    lifecycle.run_cycle(db, now=T0)
    db.commit()
    call = db.scalar(select(PortCall))
    assert call.berth_time_predicted >= call.berth_time_scheduled
    assert "Port-schedule berthing" in call.prediction_method
    assert call.berth_time_lower < call.berth_time_predicted < call.berth_time_upper


def test_robots_block_is_honoured(monkeypatch, db):
    import pytest
    monkeypatch.setattr(slpa, "_robots_allows", lambda url, agent: False)
    with pytest.raises(slpa.RobotsDisallowed):
        slpa.fetch_programme("https://www.slpa.lk/berthing-programme/", "MyBot/1.0")


def test_unmatched_ships_become_awaiting_ais_then_are_promoted_when_seen(db, ingestor):
    from app.models import ScheduledCall
    from app.services.slpa import promote_scheduled
    res = apply_programme(db, parse_programme(CSV), now=T0)            # TEST CARRIER and NOT SEEN YET: neither is on AIS yet
    db.commit()
    assert res.awaiting == 2 and db.scalar(select(PortCall)) is None
    assert {s.name_norm for s in db.scalars(select(ScheduledCall))} == {"TEST CARRIER", "NOT SEEN YET"}
    make_vessel(db, ingestor, destination="SINGAPORE")                  # AIS now reports TEST CARRIER
    assert promote_scheduled(db, now=T0) == 1
    db.commit()
    call = db.scalar(select(PortCall))
    assert call.official and call.berth_code == "3MS" and call.terminal_name.endswith("(JCT)") and call.berth_time_scheduled is not None
    assert {s.name_norm for s in db.scalars(select(ScheduledCall))} == {"NOT SEEN YET"}   # only the still-unseen one remains


def test_reimport_replaces_the_awaiting_list(db):
    from app.models import ScheduledCall
    apply_programme(db, parse_programme(CSV), now=T0)
    db.commit()
    newer = CSV.replace("TEST CARRIER", "ANOTHER SHIP").replace("NOT SEEN YET", "ANOTHER UNSEEN")
    apply_programme(db, parse_programme(newer), now=T0 + timedelta(hours=1))
    db.commit()
    assert {s.name_norm for s in db.scalars(select(ScheduledCall))} == {"ANOTHER SHIP", "ANOTHER UNSEEN"}   # old names dropped



def test_programme_with_date_group_rows():
    """The real export puts the date in its own row and leaves each ship's Date cell empty (saved as .xls HTML)."""
    html = ("<table><tr><td>Date</td><td>ETA</td><td>ETB</td><td>B/No</td><td>Vessel</td></tr>"
            "<tr><td>2026-11-20</td></tr>"
            "<tr><td></td><td>1300 20/11</td><td>1400 20/11</td><td>2MN</td><td>CMA CGM DA NANG</td></tr>"
            "<tr><td>2026-11-21</td></tr>"
            "<tr><td></td><td>0900 21/11</td><td></td><td></td><td>SOL STRIDE</td></tr></table>")
    rows = slpa.parse_programme(html)
    assert [r.vessel for r in rows] == ["CMA CGM DA NANG", "SOL STRIDE"]
    assert rows[0].etb is not None and rows[1].eta is not None and rows[1].etb is None


def test_shared_ship_name_is_ambiguous_unless_one_is_heading_to_sri_lanka(db):
    from app.models import Vessel
    a = Vessel(mmsi="636000001", name="TWIN", name_norm="TWIN", is_commercial=True, created_at=T0, updated_at=T0, position_at=T0)
    b = Vessel(mmsi="636000002", name="TWIN", name_norm="TWIN", is_commercial=True, created_at=T0, updated_at=T0, position_at=T0)
    db.add_all([a, b])
    db.flush()
    assert slpa._match_vessel(db, "TWIN") is None            # two ships, neither bound for Sri Lanka: wait for AIS
    b.lk_port = "Colombo"
    db.flush()
    assert slpa._match_vessel(db, "TWIN").id == b.id         # exactly one is: that is the one


def test_sri_lanka_ship_is_found_among_many_with_the_same_name(db):
    from app.models import Vessel
    for i in range(8):
        db.add(Vessel(mmsi=f"63600010{i}", name="SEA STAR", name_norm="SEA STAR", is_commercial=True, created_at=T0, updated_at=T0,
                      position_at=T0 + timedelta(hours=i), lk_port="Colombo" if i == 0 else None))   # the bound one is the oldest
    db.flush()
    assert slpa._match_vessel(db, "SEA STAR").mmsi == "636000100"


def test_fetch_refuses_redirects():
    import urllib.request
    handler = slpa._NoRedirect()
    req = urllib.request.Request("https://example.org/a")
    assert handler.redirect_request(req, None, 302, "Found", {}, "https://other.example/b") is None


def test_terminal_for_berth_codes():
    from app.services.slpa import TERMINALS, terminal_for

    for code, key in (("ECT1", "ECT"), ("SAGT-02", "SAGT"), ("JCT 2", "JCT")):
        assert terminal_for(code) == TERMINALS[key], code
    for code in (None, "", "2MS", "CONV", "XYZ"):
        assert terminal_for(code) is None, code


def _xlsx(path, rows):
    body = "".join(f'<row r="{n}">' + "".join(
        f'<c r="{chr(65 + i)}{n}" t="inlineStr"><is><t>{v}</t></is></c>' for i, v in enumerate(r) if v) + "</row>"
        for n, r in enumerate(rows, 1))
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml",
                   f'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>{body}</sheetData></worksheet>')


def test_cict_sheet_imports_beside_the_jct_sheet(db, tmp_path):
    from app.models import ScheduledCall

    (tmp_path / "jct.csv").write_text(CSV, encoding="utf-8")
    serial = str((T0.date() - date(1899, 12, 30)).days)
    day = f"{T0.day:02d}"
    _xlsx(tmp_path / "cict.xlsx", [["DAILY BERTHING PROGRAMME", serial], ["ETA", "ETB", "BERTH", "Vessel Name"],
                                   ["", "AT BERTH", "CICT-03", "AT BERTH SHIP"], ["", f"{day}/2300", "CICT-01", "DUE SHIP"]])
    (tmp_path / "~$cict.xlsx").write_bytes(b"lock file")
    slpa._seen_mtime.clear()
    res = slpa.sync(db, watch_dir=str(tmp_path), now=T0)
    db.commit()
    assert set(res) == {slpa.SOURCE, slpa.CICT_SOURCE}
    got = {s.name_norm: s for s in db.scalars(select(ScheduledCall))}
    assert set(got) == {"TEST CARRIER", "NOT SEEN YET", "AT BERTH SHIP", "DUE SHIP"}  # neither sheet removes the other
    assert got["AT BERTH SHIP"].eta is None and got["AT BERTH SHIP"].etb is None
    assert got["DUE SHIP"].berth_code == "CICT-01" and (got["DUE SHIP"].etb.hour, got["DUE SHIP"].etb.minute) == (17, 30)


def test_cict_day_time_crosses_month_end():
    assert slpa._day_time("01/0830", date(2026, 11, 26)).month == 12
    assert slpa._day_time("30/2200", date(2026, 12, 1)).month == 11
    assert slpa._day_time("AT BERTH", date(2026, 11, 26)) is None


def test_sagt_csv_is_its_own_source(db, tmp_path):
    from app.models import ScheduledCall

    (tmp_path / "jct.csv").write_text(CSV, encoding="utf-8")
    day = T0.strftime("%d-%b-%Y").upper()
    (tmp_path / "sagt.csv").write_text(
        '"ETA","ATA","ETD","ATD","Ship Ref.","Ship Name","Line","Service"\n'
        f'"{day} 05:00","{day} 07:05","","","R1","ARRIVED SHIP","X","S"\n'
        f'"{day} 05:00","","","{day} 09:00","R2","SAILED SHIP","X","S"\n', encoding="utf-8")
    slpa._seen_mtime.clear()
    res = slpa.sync(db, watch_dir=str(tmp_path), now=T0)
    db.commit()
    assert set(res) == {slpa.SOURCE, slpa.SAGT_SOURCE}
    got = {s.name_norm: s for s in db.scalars(select(ScheduledCall))}
    assert set(got) == {"TEST CARRIER", "NOT SEEN YET", "ARRIVED SHIP"}
    assert (got["ARRIVED SHIP"].eta.hour, got["ARRIVED SHIP"].eta.minute, got["ARRIVED SHIP"].etb) == (1, 35, None)
