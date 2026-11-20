"""MarineTraffic connector (https://servicedocs.marinetraffic.com/tag/AIS-API).

PAID: calls consume credits from your MarineTraffic account, so polling is budgeted per calendar month in the database
(every HTTP call counts, pages included) and the poller is off unless MARINETRAFFIC_POLL_ENABLED=true.

Three endpoints, chosen with MARINETRAFFIC_ENDPOINT:
  custom-area  /api/exportvessels-custom-area/{key}  v=2  vessels inside the *area of interest defined in your
               MarineTraffic account* (the area is not a request parameter). This is the one that fills the free feeds'
               coverage gap around Sri Lanka. Paged with `cursor` and `limit` (1000-5000).
  fleet        /api/exportvessels/{key}              v=9  vessels in your account's static fleet.
  vessel       /api/exportvessel/{key}               v=6  one call per IMO/MMSI listed in MARINETRAFFIC_VESSELS.
Their terms limit republishing the data, so check them before showing it publicly.

Rows (all values are strings): MMSI, IMO, LAT, LON, SPEED (knots x10), COURSE, HEADING, STATUS, TIMESTAMP, SHIPNAME,
SHIPTYPE, DESTINATION, ETA, LENGTH, WIDTH, DRAUGHT, NEXT_PORT_UNLOCODE, ... The area and fleet endpoints wrap them as
{"DATA": [...], "METADATA": {"CURSOR": ...}}; the single-vessel endpoint returns the bare list.
"""
from __future__ import annotations

import asyncio
import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any

from app.config import get_settings
from app.db import session_scope
from app.models import DataSource
from app.services.feed import FeedWriter
from app.services.ingest import PositionUpdate, StaticUpdate, utcnow

log = logging.getLogger(__name__)
SOURCE = "MarineTraffic"
KIND = "ais_rest"
BASE_URL = "https://services.marinetraffic.com/api"
ENDPOINTS = {"custom-area": ("exportvessels-custom-area", 2), "fleet": ("exportvessels", 9), "vessel": ("exportvessel", 6)}
MAX_TIMESPAN_MIN = 1440  # documented maximum look-back
PAGE_LIMIT = 1000        # documented minimum page size (fewest positions per page = fewest credits wasted)


def _f(value: Any) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _i(value: Any) -> int | None:
    f = _f(value)
    return int(f) if f is not None else None


def _ts(value: Any) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def rows_of(payload: Any) -> list[dict]:
    """The row list of either response shape (wrapped {"DATA": [...]} or the bare list)."""
    rows = payload if isinstance(payload, list) else (payload or {}).get("DATA")
    return [r for r in rows or [] if isinstance(r, dict)]


def next_cursor(payload: Any) -> str | None:
    return ((payload or {}).get("METADATA") or {}).get("CURSOR") or None if isinstance(payload, dict) else None


def parse_vessels(payload: Any) -> list[PositionUpdate | StaticUpdate]:
    """Rows -> normalised position and static updates. Rows without MMSI, time or position are dropped."""
    out: list[PositionUpdate | StaticUpdate] = []
    for v in rows_of(payload):
        at, lat, lon = _ts(v.get("TIMESTAMP")), _f(v.get("LAT")), _f(v.get("LON"))
        mmsi = str(v.get("MMSI") or "").strip()
        if not mmsi or at is None or lat is None or lon is None:
            continue
        mmsi = mmsi.zfill(9)
        name = (v.get("SHIPNAME") or "").strip() or None
        speed = _f(v.get("SPEED"))
        out.append(PositionUpdate(mmsi=mmsi, lat=lat, lon=lon, observed_at=at, source=SOURCE,
                                  sog=speed / 10 if speed is not None else None, cog=_f(v.get("COURSE")),
                                  heading=_i(v.get("HEADING")), nav_status=_i(v.get("STATUS")), name=name))
        imo = str(v.get("IMO") or "").strip()
        draught = _f(v.get("DRAUGHT"))  # documented without a unit; the sample "95" is metres x10 on the MarineTraffic site
        # An empty destination can still be known from MarineTraffic's own next-port field.
        destination = (v.get("DESTINATION") or "").strip() or (v.get("NEXT_PORT_UNLOCODE") or "").strip() or None
        out.append(StaticUpdate(mmsi=mmsi, source=SOURCE, name=name, imo=imo if len(imo) == 7 and imo.isdigit() else None,
                                callsign=(v.get("CALLSIGN") or "").strip() or None, ship_type=_i(v.get("SHIPTYPE")),
                                length_m=_f(v.get("LENGTH")), beam_m=_f(v.get("WIDTH")),
                                draught_m=draught / 10 if draught is not None else None,
                                destination=destination, eta=_ts(v.get("ETA")) if v.get("ETA") else None))
    return out


def fetch(key: str, endpoint: str, timespan_min: int, cursor: str | None = None, ident: str | None = None) -> Any:
    """One HTTP call. `ident` is an IMO (7 digits) or MMSI (9 digits) for the single-vessel endpoint."""
    path, version = ENDPOINTS[endpoint]
    params: dict[str, Any] = {"v": version, "protocol": "jsono", "timespan": min(max(timespan_min, 1), MAX_TIMESPAN_MIN)}
    if endpoint != "vessel":
        params["limit"] = PAGE_LIMIT
        if cursor:
            params["cursor"] = cursor
    elif ident:
        params["imo" if len(ident) == 7 else "mmsi"] = ident
    req = urllib.request.Request(f"{BASE_URL}/{path}/{urllib.parse.quote(key, safe='')}?{urllib.parse.urlencode(params)}",
                                 headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 - fixed https base URL
        return json.loads(resp.read().decode("utf-8"))


# ------------------------------------------------------------------ monthly call budget (persisted)
def _period(now: datetime) -> str:
    return now.strftime("%Y-%m")


def calls_used(now: datetime | None = None) -> int:
    now = now or utcnow()
    with session_scope() as db:
        row = db.get(DataSource, SOURCE)
        return (row.quota_used or 0) if row and row.quota_period == _period(now) else 0


def _spend(n: int, now: datetime) -> None:
    with session_scope() as db:
        row = db.get(DataSource, SOURCE)
        if row is None:
            row = DataSource(name=SOURCE, kind=KIND, status="connecting", records_received=0, records_rejected=0)
            db.add(row)
        if row.quota_period != _period(now):
            row.quota_period, row.quota_used = _period(now), 0
        row.quota_used = (row.quota_used or 0) + n


def _parse_checked(payload: Any) -> list[PositionUpdate | StaticUpdate]:
    updates = parse_vessels(payload)
    if rows_of(payload) and not updates:
        raise ValueError(f"MarineTraffic returned {len(rows_of(payload))} rows but none were readable; field names may differ")
    return updates


def poll_once(writer: FeedWriter, key: str, endpoint: str, timespan_min: int, max_pages: int = 1,
              idents: list[str] | None = None, budget_left: int = 1_000_000, now: datetime | None = None,
              fetcher=fetch) -> int:
    """One budgeted poll. Every HTTP call is counted first (a failed request can still cost credits) and the poll stops
    when `budget_left` calls are spent. Returns the number of updates submitted."""
    now = now or utcnow()
    submitted = 0
    if endpoint == "vessel":
        requests: list[str | None] = list(idents or [])[:max(0, budget_left)]
        for ident in requests:
            _spend(1, now)
            for u in _parse_checked(fetcher(key, endpoint, timespan_min, None, ident)):
                writer.submit(u)
                submitted += 1
    else:
        cursor: str | None = None
        for _ in range(min(max_pages, max(0, budget_left))):
            _spend(1, now)
            payload = fetcher(key, endpoint, timespan_min, cursor, None)
            for u in _parse_checked(payload):
                writer.submit(u)
                submitted += 1
            cursor = next_cursor(payload)
            if not cursor or not rows_of(payload):
                break
    writer.note_status("connected")
    return submitted


async def run(stop: asyncio.Event, writer: FeedWriter) -> None:
    s = get_settings()
    interval = s.marinetraffic_poll_minutes * 60
    idents = [x.strip() for x in s.marinetraffic_vessels.split(",") if x.strip().isdigit() and len(x.strip()) in (7, 9)]
    if s.marinetraffic_endpoint == "vessel" and not idents:
        msg = "MARINETRAFFIC_VESSELS needs 7-digit IMO or 9-digit MMSI numbers for the single-vessel endpoint"
        log.error("MarineTraffic disabled: %s", msg)
        writer.note_error(msg, status="not_configured")
        return
    log.info("MarineTraffic poller: endpoint=%s every %d min, budget %d calls/month", s.marinetraffic_endpoint,
             s.marinetraffic_poll_minutes, s.marinetraffic_monthly_budget)
    while not stop.is_set():
        used = await asyncio.to_thread(calls_used)
        left = s.marinetraffic_monthly_budget - used
        if left <= 0:
            log.warning("MarineTraffic monthly budget spent (%d/%d calls)", used, s.marinetraffic_monthly_budget)
            writer.note_error(f"Monthly call budget spent ({used}/{s.marinetraffic_monthly_budget})", status="quota_exhausted")
        else:
            try:
                n = await asyncio.to_thread(poll_once, writer, s.marinetraffic_key, s.marinetraffic_endpoint,
                                            s.marinetraffic_poll_minutes, s.marinetraffic_max_pages, idents, left)
                log.info("MarineTraffic poll: %d updates (%d calls used this month before it)", n, used)
            except urllib.error.HTTPError as exc:
                writer.note_error(f"HTTP {exc.code} from MarineTraffic", status="degraded")
                log.warning("MarineTraffic HTTP %s", exc.code)
            except Exception as exc:  # noqa: BLE001 - keep polling; never log the URL (it contains the key)
                why = str(exc) if isinstance(exc, ValueError) else type(exc).__name__  # our own messages carry no URL or key
                writer.note_error(why, status="degraded")
                log.warning("MarineTraffic poll failed: %s", why)
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except TimeoutError:
            pass
