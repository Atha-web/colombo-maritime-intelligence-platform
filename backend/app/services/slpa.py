"""SLPA Berthing Programme ingestion (scheduled berth times).

The programme (https://www.slpa.lk/berthing-programme/) lists, per vessel: Date, ETA, ETB, B/No (berth), Vessel,
Service, STATUS, REF. NO, REMARKS, ETC. Times are written "HHMM DD/MM" in Sri Lanka time; ETB (estimated time of
berthing) becomes the call's *scheduled* berth time, which the lifecycle engine uses to predict the actual berthing.
The page carries no IMO/MMSI, so vessels are matched by normalised name against ships already seen on AIS;
unmatched rows are reported and retried on every sync.

CICT's daily berthing programme (.xlsx, first sheet) and SAGT's vessel schedule (.csv with a "Ship Name" column) are
imported from the same folder as separate sources.

Files are imported from SLPA_WATCH_DIR: drop the CSV (or the .xls HTML table) exported from the page there; it is imported
when the file changes. There is no automatic download: SLPA's robots.txt did not allow it.
"""
from __future__ import annotations

import csv
import io
import logging
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.classify import normalize_name, parse_colombo_destination
from app.geo import distance_to_port_nm
from app.models import PortCall, ScheduledCall, Vessel
from app.services.ingest import record_source, utcnow
from app.services.lifecycle import ACTIVE, cancel_call, release_schedule_binding

log = logging.getLogger(__name__)

SOURCE = "SLPA Berthing Programme"
SLT = timezone(timedelta(hours=5, minutes=30))
STALE_ROW = timedelta(hours=72)  # rows whose berth time is this far in the past are history, not schedule
NEARBY_NM = 200.0                  # a name match counts if the ship was recently this close to Colombo
NEARBY_MAX_AGE = timedelta(hours=72)
_TIME = re.compile(r"(\d{3,4})\s+(\d{1,2})/(\d{1,2})")


# Berthing places at Colombo (PRD; slpa.lk terminal pages). Order is the display order.
TERMINALS = {
    "JCT": "Jaya Container Terminal (JCT)",
    "ECT": "East Container Terminal (ECT)",
    "UCT": "Unity Container Terminal (UCT)",
    "SAGT": "South Asia Gateway Terminals (SAGT)",
    "CICT": "Colombo International Container Terminal (CICT)",
    "CWIT": "Colombo West International Terminal (CWIT)",
    "CONV": "Conventional cargo and passenger berths",  # shortcut: no verified berth codes, add them when SLPA confirms them
}


# The SLPA programme is Jaya Container Terminal's sheet, so every row is JCT, including berths coded ECT1/ECT2.
CICT_SOURCE = "CICT Berthing Programme"
SAGT_SOURCE = "SAGT Vessel Schedule"
# Each programme is one terminal's sheet.
SHEET_TERMINALS = {SOURCE: TERMINALS["JCT"], CICT_SOURCE: TERMINALS["CICT"], SAGT_SOURCE: TERMINALS["SAGT"]}


def terminal_for(berth: str | None) -> str | None:
    """Terminal for a berth code, or None if the code is not recognised."""
    code = (berth or "").strip().upper()
    prefix = re.match(r"[A-Z]*", code).group()
    return TERMINALS[prefix] if prefix in TERMINALS and prefix != "CONV" else None


@dataclass
class ProgrammeRow:
    vessel: str
    eta: datetime | None
    etb: datetime | None
    berth: str | None
    ref: str | None
    service: str | None
    listed_at_berth: date | None = None  # sheet date, for rows marked AT BERTH instead of a berthing time

    @property
    def listed_since(self) -> datetime | None:
        """Start of the sheet's day: AT BERTH rows expire from the sheet's date, however often it is imported."""
        d = self.listed_at_berth
        return datetime(d.year, d.month, d.day, tzinfo=SLT).astimezone(timezone.utc) if d else None

    def __post_init__(self) -> None:  # PostgreSQL rejects text longer than its column, which would fail the whole import
        self.vessel = self.vessel[:120]
        self.berth, self.ref, self.service = ((x[:n] if x else x) for x, n in
                                              ((self.berth, 60), (self.ref, 160), (self.service, 80)))


@dataclass
class SyncResult:
    rows: int = 0
    imported: int = 0
    updated: int = 0
    unmatched: list[str] = field(default_factory=list)
    awaiting: int = 0
    skipped: int = 0


# ---------------------------------------------------------------- parsing
def parse_slpa_time(text: str | None, ref: date) -> datetime | None:
    """'1200 17/11' -> aware datetime. Year comes from the row date; handles the December/January rollover."""
    m = _TIME.search(text or "")
    if not m:
        return None  # blank, or a note such as "EX: CICT"
    hhmm, day, month = m.group(1).zfill(4), int(m.group(2)), int(m.group(3))
    hour, minute = int(hhmm[:2]), int(hhmm[2:])
    try:
        d = date(ref.year, month, day)
        if (d - ref).days > 180:
            d = date(ref.year - 1, month, day)
        elif (ref - d).days > 180:
            d = date(ref.year + 1, month, day)
        return datetime(d.year, d.month, d.day, hour, minute, tzinfo=SLT).astimezone(timezone.utc)
    except ValueError:
        return None


class _TableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._row is not None and self._cell is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None


def _table_rows(text: str) -> list[dict[str, str]]:
    if "<table" in text.lower():
        p = _TableParser()
        p.feed(text)
        raw = p.rows
    else:
        raw = list(csv.reader(io.StringIO(text)))
    header_at = next((i for i, r in enumerate(raw) if {"vessel", "etb"} <= {c.strip().lower() for c in r}), None)
    if header_at is None:
        raise ValueError("No Berthing Programme table found (expected columns include Date, ETA, ETB, Vessel)")
    header = [c.strip().lower() for c in raw[header_at]]
    # The page groups ships under a date row ("2026-11-19" alone in the row); each ship row then has an empty Date cell.
    rows: list[dict[str, str]] = []
    current = ""
    for r in raw[header_at + 1:]:
        cells = [c.strip() for c in r]
        if not any(cells):
            continue
        if len([c for c in cells if c]) == 1 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", next(c for c in cells if c)):
            current = next(c for c in cells if c)
            continue
        row = dict(zip(header, r))
        if not (row.get("date") or "").strip():
            row["date"] = current
        rows.append(row)
    return rows


def parse_programme(text: str) -> list[ProgrammeRow]:
    out: list[ProgrammeRow] = []
    for r in _table_rows(text):
        name = normalize_name(r.get("vessel"))
        try:
            ref_date = date.fromisoformat((r.get("date") or "").strip()[:10])
        except ValueError:
            continue
        if not name:
            continue
        out.append(ProgrammeRow(vessel=name, eta=parse_slpa_time(r.get("eta"), ref_date),
                                etb=parse_slpa_time(r.get("etb"), ref_date),
                                berth=(r.get("b/no") or "").strip() or None,
                                ref=(r.get("ref. no") or r.get("ref no") or "").strip() or None,
                                service=(r.get("service") or "").strip() or None))
    return out


_XLSX = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_DAY_TIME = re.compile(r"(\d{1,2})/(\d{4})")


def _xlsx_rows(path: Path) -> list[list[str]]:
    """Cell text of the first worksheet, one list per row, positioned by column letter."""
    with zipfile.ZipFile(path) as z:
        shared = ([] if "xl/sharedStrings.xml" not in z.namelist() else
                  ["".join(t.text or "" for t in si.iter(_XLSX + "t"))
                   for si in ET.fromstring(z.read("xl/sharedStrings.xml")).iter(_XLSX + "si")])
        sheet = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
    out = []
    for row in sheet.iter(_XLSX + "row"):
        cells: dict[int, str] = {}
        for c in row.findall(_XLSX + "c"):
            col = 0
            for ch in re.match(r"[A-Z]+", c.get("r")).group():
                col = col * 26 + ord(ch) - 64
            v = c.find(_XLSX + "v")
            if v is None:
                text = "".join(t.text or "" for t in c.iter(_XLSX + "t"))
            else:
                text = shared[int(v.text)] if c.get("t") == "s" else v.text or ""
            cells[col - 1] = " ".join(text.split())
        out.append([cells.get(i, "") for i in range(max(cells, default=-1) + 1)])
    return out


def _day_time(text: str, sheet: date) -> datetime | None:
    """CICT's '26/0710' (day/time, Sri Lanka). The month is whichever puts it closest to the sheet date."""
    m = _DAY_TIME.fullmatch(text)
    if not m:
        return None
    day, hour, minute = int(m.group(1)), int(m.group(2)[:2]), int(m.group(2)[2:])
    options = []
    for shift in (-1, 0, 1):
        month = sheet.year * 12 + sheet.month - 1 + shift
        try:
            options.append(datetime(month // 12, month % 12 + 1, day, hour, minute, tzinfo=SLT))
        except ValueError:
            pass
    return min(options, key=lambda d: abs((d.date() - sheet).days)).astimezone(timezone.utc) if options else None


def parse_cict(path: Path) -> list[ProgrammeRow]:
    rows = _xlsx_rows(path)
    at = next((i for i, r in enumerate(rows) if {"ETB", "BERTH", "Vessel Name"} <= set(r)), None)
    if at is None:
        raise ValueError("No CICT berthing programme found (expected columns ETA, ETB, BERTH, Vessel Name)")
    # The sheet date is an Excel serial number in the title area.
    serial = next((int(float(c)) for r in rows[:at] for c in r if re.fullmatch(r"[45]\d{4}(\.\d+)?", c)), None)
    if serial is None:
        raise ValueError("CICT berthing programme has no sheet date")
    sheet_date = date(1899, 12, 30) + timedelta(days=serial)
    out = []
    for cells in rows[at + 1:]:
        r = dict(zip(rows[at], cells))
        name = normalize_name(r.get("Vessel Name"))
        if not name:
            continue
        eta_text, etb_text = r.get("ETA", ""), r.get("ETB", "")
        out.append(ProgrammeRow(vessel=name, eta=_day_time(eta_text, sheet_date), etb=_day_time(etb_text, sheet_date),
                                berth=r.get("BERTH") or None, ref=r.get("Vessel Reference") or None,
                                service=r.get("Service") or None,
                                listed_at_berth=sheet_date if "AT BERTH" in (eta_text.upper(), etb_text.upper()) else None))
    return out


def parse_sagt(path: Path) -> list[ProgrammeRow]:
    """SAGT has arrivals only (no berthing time or berth). The actual arrival replaces the estimate; sailed ships are dropped."""
    reader = csv.DictReader(io.StringIO(path.read_text(encoding="utf-8-sig", errors="replace")))
    if not {"ETA", "ATA", "ATD", "Ship Name"} <= set(reader.fieldnames or []):
        raise ValueError("No SAGT vessel schedule found (expected columns ETA, ATA, ATD, Ship Name)")

    def when(text: str | None) -> datetime | None:  # '26-NOV-2026 07:05', Sri Lanka time
        try:
            return datetime.strptime((text or "").strip(), "%d-%b-%Y %H:%M").replace(tzinfo=SLT).astimezone(timezone.utc)
        except ValueError:
            return None

    return [ProgrammeRow(vessel=name, eta=when(r["ATA"]) or when(r["ETA"]), etb=None, berth=None,
                         ref=r.get("Ship Ref.") or None, service=r.get("Service") or None)
            for r in reader if (name := normalize_name(r["Ship Name"])) and not (r["ATD"] or "").strip()]


# ---------------------------------------------------------------- applying
def _heading_here(v: Vessel, now: datetime) -> bool:
    """Evidence besides the name. A mark that came from a schedule does not count: that would be circular."""
    if v.lk_port is not None or (v.colombo_bound and not (v.colombo_bound_basis or "").startswith("Port schedule")):
        return True
    return (v.lat is not None and v.position_at is not None and now - v.position_at <= NEARBY_MAX_AGE
            and distance_to_port_nm(v.lat, v.lon) <= NEARBY_NM)


def _match_vessel(db: Session, name: str, now: datetime | None = None) -> Vessel | None:
    """The one ship with this name that is also heading for Sri Lanka or recently near Colombo, else None. Names are not
    unique worldwide, so a name alone is never enough; the entry waits until AIS gives that evidence."""
    now = now or utcnow()
    same_name = db.scalars(select(Vessel).where(Vessel.name_norm == name,
                                                or_(Vessel.is_commercial.is_(True), Vessel.ship_type.is_(None))))
    ships = [v for v in same_name if _heading_here(v, now)]
    return ships[0] if len(ships) == 1 else None


def _accepted_match(db: Session, name: str, source: str) -> Vessel | None:
    """The ship already matched to this sheet's entry. Evidence ages (no AIS near Colombo), so it is only needed once.
    off_sheet is False only on matches made under the evidence rule: older ones are NULL, dropped ones True."""
    ships = list(db.scalars(select(Vessel).join(PortCall, PortCall.vessel_id == Vessel.id).where(
        Vessel.name_norm == name, PortCall.source == source, PortCall.off_sheet.is_(False),
        PortCall.status.in_(ACTIVE)).limit(2)))
    return ships[0] if len(ships) == 1 else None


def _upsert_call(db: Session, v: Vessel, row: ProgrammeRow, now: datetime, source: str) -> bool:
    """Create or refresh the open Colombo call for a matched vessel. Returns True if a new call was opened."""
    v.colombo_bound, v.colombo_bound_basis = True, f"Port schedule: {source}"
    call = db.scalar(select(PortCall).where(PortCall.vessel_id == v.id, PortCall.status.in_(ACTIVE)))
    is_new = call is None
    if call is None:
        call = PortCall(vessel_id=v.id, status="expected", opened_at=now, updated_at=now)
        db.add(call)
    call.official, call.source, call.source_reference = True, source, row.ref
    if row.eta:
        call.eta_reported = row.eta
    if row.etb and call.berth_time_actual is None:
        call.berth_time_scheduled = row.etb
    call.berth_code = row.berth or call.berth_code
    call.terminal_name = SHEET_TERMINALS[source]
    call.off_sheet = False
    call.sheet_at_berth_at = row.listed_since
    call.updated_at = now
    db.flush()
    return is_new


def _withdraw_schedule(call: PortCall) -> None:
    """The sheet dropped this ship before it berthed: remove what the sheet said, leaving only what AIS says."""
    v = call.vessel
    release_schedule_binding(v)
    if not v.colombo_bound:
        v.colombo_bound, v.colombo_bound_basis = parse_colombo_destination(v.destination)
    call.official, call.source, call.source_reference = False, "AIS inference", None
    call.eta_reported, call.berth_time_scheduled = v.reported_eta, None
    call.berth_code = call.terminal_name = call.sheet_at_berth_at = None


def apply_programme(db: Session, rows: list[ProgrammeRow], now: datetime | None = None, source: str = SOURCE) -> SyncResult:
    """Matched ships become port calls; unmatched ones are kept as schedule-only "awaiting AIS" entries."""
    now = now or utcnow()
    res = SyncResult(rows=len(rows))
    seen: set[int] = set()
    pending: dict[str, ProgrammeRow] = {}
    for row in rows:
        when = row.etb or row.eta
        when = when or row.listed_since
        if when is None or when < now - STALE_ROW:
            res.skipped += 1
            continue
        v = _match_vessel(db, row.vessel, now) or _accepted_match(db, row.vessel, source)
        if v is None:
            res.unmatched.append(row.vessel)
            pending.setdefault(row.vessel, row)      # the first (soonest) row for a name wins
            continue
        if v.id in seen:  # a vessel can appear twice (e.g. two calls); the first (soonest) row wins this sync
            res.skipped += 1
            continue
        seen.add(v.id)
        if _upsert_call(db, v, row, now, source):
            res.imported += 1
        else:
            res.updated += 1
    db.flush()
    listed = {row.vessel for row in rows}
    # An empty sheet is more likely a bad export than an empty port, so it changes no matched visit.
    for call in db.scalars(select(PortCall).where(PortCall.source == source, PortCall.status.in_(ACTIVE))) if rows else []:
        if call.vessel_id in seen:
            continue
        call.off_sheet = True
        # Still listed, but this ship no longer qualifies as the match (e.g. matched by name alone): undo the visit.
        if call.vessel.name_norm in pending and call.status in ("expected", "approaching"):
            cancel_call(call, now, "Schedule entry no longer matched: nothing besides the name links it to this ship")
        elif call.vessel.name_norm not in listed and call.status in ("expected", "approaching", "anchorage"):
            _withdraw_schedule(call)
    # The programme is the source of truth for its own awaiting entries: add new names, refresh known ones, drop the rest.
    # It takes over an entry another source created for the same ship, and only removes entries it created itself.
    # shortcut: a ship on two terminals' sheets keeps the one imported last; key entries by source if that happens.
    existing = {s.name_norm: s for s in db.scalars(select(ScheduledCall))}
    for name, row in pending.items():
        s = existing.pop(name, None) or ScheduledCall(name_norm=name, vessel_name=name, source=source, updated_at=now)
        s.source = source
        s.eta, s.etb, s.berth_code, s.service, s.source_reference = row.eta, row.etb, row.berth, row.service, row.ref
        # With no times, updated_at is what the entry expires from: the sheet's date for AT BERTH rows.
        s.updated_at = row.listed_since if row.eta is None and row.etb is None and row.listed_since else now
        db.add(s)
    for stale in existing.values():
        if stale.source == source:
            db.delete(stale)
    res.awaiting = len(pending)
    db.flush()
    return res


def promote_scheduled(db: Session, now: datetime | None = None) -> int:
    """Turn awaiting entries into tracked calls once AIS has reported a vessel with the same name. Cheap; runs every cycle."""
    now = now or utcnow()
    promoted = 0
    for s in list(db.scalars(select(ScheduledCall).where(ScheduledCall.source.in_(SHEET_TERMINALS)))):
        if (s.etb or s.eta or s.updated_at) < now - STALE_ROW:  # no times = listed AT BERTH, aged from the sheet date
            db.delete(s)
            continue
        v = _match_vessel(db, s.name_norm, now)
        if v is None:
            continue
        at_berth = s.updated_at.astimezone(SLT).date() if s.etb is None and s.eta is None else None
        _upsert_call(db, v, ProgrammeRow(vessel=s.name_norm, eta=s.eta, etb=s.etb, berth=s.berth_code, ref=s.source_reference,
                                         service=s.service, listed_at_berth=at_berth), now, s.source)
        db.delete(s)
        promoted += 1
    db.flush()
    return promoted


# ---------------------------------------------------------------- reading the watch folder
_seen_mtime: dict[str, float] = {}


def _sheet_source(path: Path) -> str | None:
    """Which programme a watched file is. SAGT and SLPA can both be .csv, so SAGT is told apart by its header."""
    suffix = path.suffix.lower()
    if path.name.startswith("~$"):  # Excel's lock file
        return None
    if suffix == ".xlsx":
        return CICT_SOURCE
    if suffix == ".csv":
        with path.open(encoding="utf-8-sig", errors="replace") as f:
            if "Ship Name" in f.readline():
                return SAGT_SOURCE
    return SOURCE if suffix in (".csv", ".html", ".htm", ".xls") else None


def newest_watched_file(watch_dir: str, source: str) -> tuple[Path, float] | None:
    files = [p for p in Path(watch_dir).glob("*") if _sheet_source(p) == source] if Path(watch_dir).is_dir() else []
    if not files:
        return None
    p = max(files, key=lambda f: f.stat().st_mtime)
    return p, p.stat().st_mtime


def _parse_text_file(path: Path) -> list[ProgrammeRow]:
    return parse_programme(path.read_text(encoding="utf-8-sig", errors="replace"))


# One newest file per programme.
_WATCHED = ((SOURCE, _parse_text_file), (CICT_SOURCE, parse_cict), (SAGT_SOURCE, parse_sagt))


def sync(db: Session, *, watch_dir: str, now: datetime | None = None) -> dict[str, SyncResult]:
    """One pass over the watch folder: the results per programme that had something new. Each file is committed on its
    own, and one that fails does not block the others."""
    results: dict[str, SyncResult] = {}

    def failed(source: str, what: str, exc: Exception) -> None:
        log.exception("%s: %s failed", source, what)
        db.rollback()
        record_source(db, source, "port_schedule", error=f"{type(exc).__name__}: {exc}", now=now)
        db.commit()

    for source, parse in _WATCHED:
        try:
            found = newest_watched_file(watch_dir, source)
            if not found or _seen_mtime.get(str(found[0])) == found[1]:
                continue
            rows = parse(found[0])
        except OSError as exc:  # locked or vanished: try again on the next pass
            failed(source, "opening the file", exc)
            continue
        except Exception as exc:  # noqa: BLE001 - unreadable content: wait until the file changes
            _seen_mtime[str(found[0])] = found[1]
            failed(source, f"reading {found[0].name}", exc)
            continue
        try:
            res = apply_programme(db, rows, now=now, source=source)
            # Awaiting-AIS ships are valid schedule entries, not rejections.
            record_source(db, source, "port_schedule", ok=res.imported + res.updated + res.awaiting,
                          rejected=0, now=now, status="connected")
            db.commit()
        except Exception as exc:  # noqa: BLE001 - e.g. database briefly unavailable: retried on the next pass
            failed(source, "saving the import", exc)
            continue
        _seen_mtime[str(found[0])] = found[1]  # only now: a failed save must be retried
        results[source] = res
        if res.unmatched:
            log.info("%s: %d vessel(s) not on AIS yet: %s", source, len(res.unmatched), ", ".join(res.unmatched[:10]))
    return results
