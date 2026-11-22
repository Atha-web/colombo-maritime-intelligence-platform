"""SLPA Berthing Programme ingestion (scheduled berth times).

The programme (https://www.slpa.lk/berthing-programme/) lists, per vessel: Date, ETA, ETB, B/No (berth), Vessel,
Service, STATUS, REF. NO, REMARKS, ETC. Times are written "HHMM DD/MM" in Sri Lanka time; ETB (estimated time of
berthing) becomes the call's *scheduled* berth time, which the lifecycle engine uses to predict the actual berthing.
The page carries no IMO/MMSI, so vessels are matched by normalised name against ships already seen on AIS;
unmatched rows are reported and retried on every sync.

Two ways in:
  * watch folder (SLPA_WATCH_DIR): drop the CSV (or the .xls HTML table) exported from the page; it is imported when the file changes.
  * fetch (SLPA_PROGRAMME_URL + SLPA_USER_AGENT): polled at most every 30 minutes. robots.txt is always checked and
    the fetch is skipped (status "blocked_by_robots") unless the site allows that user-agent. There is no override.
"""
from __future__ import annotations

import csv
import io
import logging
import re
import urllib.request
import urllib.robotparser
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.classify import normalize_name
from app.models import PortCall, ScheduledCall, Vessel
from app.services.ingest import record_source, utcnow
from app.services.lifecycle import ACTIVE

log = logging.getLogger(__name__)

SOURCE = "SLPA Berthing Programme"
SLT = timezone(timedelta(hours=5, minutes=30))
MIN_POLL_MINUTES = 30
STALE_ROW = timedelta(hours=72)  # rows whose berth time is this far in the past are history, not schedule
_TIME = re.compile(r"(\d{3,4})\s+(\d{1,2})/(\d{1,2})")


class RobotsDisallowed(Exception):
    pass


@dataclass
class ProgrammeRow:
    vessel: str
    eta: datetime | None
    etb: datetime | None
    berth: str | None
    ref: str | None
    service: str | None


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


# ---------------------------------------------------------------- applying
def _match_vessel(db: Session, name: str) -> Vessel | None:
    """The ship with this name, or None. Names are not unique worldwide: when several ships share one, only a ship already
    heading for Sri Lanka counts, and if that is still not exactly one ship the match is ambiguous and we wait for AIS."""
    base = (select(Vessel).where(Vessel.name_norm == name, or_(Vessel.is_commercial.is_(True), Vessel.ship_type.is_(None)))
            .order_by(Vessel.position_at.desc().nulls_last()))
    ships = list(db.scalars(base.limit(2)))
    if len(ships) > 1:
        ships = list(db.scalars(base.where(or_(Vessel.colombo_bound.is_(True), Vessel.lk_port.is_not(None))).limit(2)))
    return ships[0] if len(ships) == 1 else None


def _upsert_call(db: Session, v: Vessel, row: ProgrammeRow, now: datetime) -> bool:
    """Create or refresh the open Colombo call for a matched vessel. Returns True if a new call was opened."""
    v.colombo_bound, v.colombo_bound_basis = True, f"Port schedule: {SOURCE}"
    call = db.scalar(select(PortCall).where(PortCall.vessel_id == v.id, PortCall.status.in_(ACTIVE)))
    is_new = call is None
    if call is None:
        call = PortCall(vessel_id=v.id, status="expected", opened_at=now, updated_at=now)
        db.add(call)
    call.official, call.source, call.source_reference = True, SOURCE, row.ref
    if row.eta:
        call.eta_reported = row.eta
    if row.etb and call.berth_time_actual is None:
        call.berth_time_scheduled = row.etb
    call.berth_code = row.berth or call.berth_code
    call.updated_at = now
    db.flush()
    return is_new


def apply_programme(db: Session, rows: list[ProgrammeRow], now: datetime | None = None) -> SyncResult:
    """Matched ships become port calls; unmatched ones are kept as schedule-only "awaiting AIS" entries."""
    now = now or utcnow()
    res = SyncResult(rows=len(rows))
    seen: set[int] = set()
    pending: dict[str, ProgrammeRow] = {}
    for row in rows:
        when = row.etb or row.eta
        if when is None or when < now - STALE_ROW:
            res.skipped += 1
            continue
        v = _match_vessel(db, row.vessel)
        if v is None:
            res.unmatched.append(row.vessel)
            pending.setdefault(row.vessel, row)      # the first (soonest) row for a name wins
            continue
        if v.id in seen:  # a vessel can appear twice (e.g. two calls); the first (soonest) row wins this sync
            res.skipped += 1
            continue
        seen.add(v.id)
        if _upsert_call(db, v, row, now):
            res.imported += 1
        else:
            res.updated += 1
    # The programme is the source of truth for the awaiting list: add new names, refresh known ones, drop the rest.
    # The official programme wins: it takes over an entry another source (Kpler) created for the same ship, and it only
    # removes entries it created itself.
    existing = {s.name_norm: s for s in db.scalars(select(ScheduledCall))}
    for name, row in pending.items():
        s = existing.pop(name, None) or ScheduledCall(name_norm=name, vessel_name=name, source=SOURCE, updated_at=now)
        s.source = SOURCE
        s.eta, s.etb, s.berth_code, s.service, s.source_reference, s.updated_at = row.eta, row.etb, row.berth, row.service, row.ref, now
        db.add(s)
    for stale in existing.values():
        if stale.source == SOURCE:
            db.delete(stale)
    res.awaiting = len(pending)
    db.flush()
    return res


def promote_scheduled(db: Session, now: datetime | None = None) -> int:
    """Turn awaiting entries into tracked calls once AIS has reported a vessel with the same name. Cheap; runs every cycle."""
    now = now or utcnow()
    promoted = 0
    for s in list(db.scalars(select(ScheduledCall).where(ScheduledCall.source == SOURCE))):
        if (s.etb or s.eta or now) < now - STALE_ROW:
            db.delete(s)
            continue
        v = _match_vessel(db, s.name_norm)
        if v is None:
            continue
        _upsert_call(db, v, ProgrammeRow(vessel=s.name_norm, eta=s.eta, etb=s.etb, berth=s.berth_code, ref=s.source_reference,
                                         service=s.service), now)
        db.delete(s)
        promoted += 1
    db.flush()
    return promoted


# ---------------------------------------------------------------- acquiring the programme
def _robots_allows(url: str, agent: str) -> bool:
    parts = urlsplit(url)
    rp = urllib.robotparser.RobotFileParser(f"{parts.scheme}://{parts.netloc}/robots.txt")
    rp.read()
    return rp.can_fetch(agent, url)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch_programme(url: str, agent: str) -> str:
    if not _robots_allows(url, agent):
        raise RobotsDisallowed(f"robots.txt at {urlsplit(url).netloc} does not allow user-agent {agent!r}")
    req = Request(url, headers={"User-Agent": agent, "Accept": "text/html,text/csv"})
    # Redirects are refused: robots.txt was checked for this URL only, not for wherever a redirect would lead.
    opener = urllib.request.build_opener(_NoRedirect)
    with opener.open(req, timeout=30) as resp:  # noqa: S310 - scheme is https from settings
        return resp.read().decode(resp.headers.get_content_charset() or "utf-8", errors="replace")


_seen_mtime: dict[str, float] = {}


def newest_watched_file(watch_dir: str) -> tuple[Path, float] | None:
    files = [p for p in Path(watch_dir).glob("*") if p.suffix.lower() in (".csv", ".html", ".htm", ".xls")] if Path(watch_dir).is_dir() else []
    if not files:
        return None
    p = max(files, key=lambda f: f.stat().st_mtime)
    return p, p.stat().st_mtime


def sync(db: Session, *, watch_dir: str = "", url: str = "", agent: str = "", now: datetime | None = None) -> SyncResult | None:
    """One sync pass. Returns None when there was nothing new. Raises on fetch/parse problems (caller records them)."""
    text = None
    found = newest_watched_file(watch_dir) if watch_dir else None
    if found and _seen_mtime.get(str(found[0])) != found[1]:
        text = found[0].read_text(encoding="utf-8-sig", errors="replace")
        _seen_mtime[str(found[0])] = found[1]
    elif url and agent:
        text = fetch_programme(url, agent)
    if text is None:
        return None
    result = apply_programme(db, parse_programme(text), now=now)
    # Awaiting-AIS ships are valid schedule entries, not rejections.
    record_source(db, SOURCE, "port_schedule", ok=result.imported + result.updated + result.awaiting,
                  rejected=0, now=now, status="connected")
    if result.unmatched:
        log.info("SLPA programme: %d vessel(s) not on AIS yet: %s", len(result.unmatched), ", ".join(result.unmatched[:10]))
    return result
