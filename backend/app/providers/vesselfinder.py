"""VesselFinder Vessels API connector (https://api.vesselfinder.com/docs/vessels.html).

PAID, credit-based, and aimed at one gap: Colombo-bound ships that the free terrestrial AIS feed has not heard for a while
(mid-ocean). Only those ships are asked for, in one request per poll, so a poll costs a handful of credits.

Cost: the docs price an AIS record at 1 credit; VesselFinder's site prices satellite records at 10. The record's `SRC`
field says which it was ("TER" = terrestrial), so credits are counted from `SRC` and the budget check assumes the satellite
price (VESSELFINDER_SAT_CREDITS) for every ship before asking. A failed request is not counted (the docs do not say whether
it is charged). The monthly budget is in credits and the poller is off unless VESSELFINDER_POLL_ENABLED=true.
Their terms limit republishing the data, so check them before showing it publicly.

Response: a JSON list with one {"AIS": {...}} object per vessel; an object with an "error" key on failure.
SPEED and DRAUGHT units are not stated in the docs; knots and metres are assumed from the examples.
"""
from __future__ import annotations

import asyncio
import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import or_, select

from app.config import get_settings
from app.db import session_scope
from app.models import Vessel
from app.services import quota
from app.services.feed import FeedWriter
from app.services.ingest import PositionUpdate, StaticUpdate, utcnow

log = logging.getLogger(__name__)
SOURCE = "VesselFinder"
KIND = "ais_rest"
URL = "https://api.vesselfinder.com/vessels"


def _f(value: Any) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _ts(value: Any) -> datetime | None:
    text = str(value or "").replace(" UTC", "").strip()
    try:
        return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def records_of(payload: Any) -> list[dict]:
    """The AIS records of a response. An error object raises (its text is VesselFinder's and carries no key)."""
    if isinstance(payload, dict) and payload.get("error"):
        raise ValueError(f"VesselFinder error: {str(payload['error'])[:80]}")
    return [r["AIS"] for r in payload if isinstance(r, dict) and isinstance(r.get("AIS"), dict)] if isinstance(payload, list) else []


def credits_for(records: list[dict], sat_credits: int) -> int:
    """1 credit per terrestrial record, `sat_credits` for anything that is not terrestrial."""
    return sum(1 if r.get("SRC") == "TER" else sat_credits for r in records)


def parse_vessels(payload: Any) -> list[PositionUpdate | StaticUpdate]:
    out: list[PositionUpdate | StaticUpdate] = []
    for r in records_of(payload):
        at, lat, lon = _ts(r.get("TIMESTAMP")), _f(r.get("LATITUDE")), _f(r.get("LONGITUDE"))
        mmsi = str(r.get("MMSI") or "").strip()
        if not mmsi or at is None or lat is None or lon is None:
            continue
        mmsi = mmsi.zfill(9)
        name = (r.get("NAME") or "").strip() or None
        where = "terrestrial" if r.get("SRC") == "TER" else "satellite"  # shown as the position's source
        nav = _f(r.get("NAVSTAT"))
        out.append(PositionUpdate(mmsi=mmsi, lat=lat, lon=lon, observed_at=at, source=f"{SOURCE} {where}", sog=_f(r.get("SPEED")),
                                  cog=_f(r.get("COURSE")), heading=int(h) if (h := _f(r.get("HEADING"))) is not None else None,
                                  nav_status=int(nav) if nav is not None else None, name=name))
        imo = str(r.get("IMO") or "").strip()
        a, b, c, d = (_f(r.get(k)) for k in "ABCD")
        out.append(StaticUpdate(mmsi=mmsi, source=SOURCE, name=name, imo=imo if len(imo) == 7 and imo.isdigit() else None,
                                callsign=(r.get("CALLSIGN") or "").strip() or None,
                                length_m=a + b if a is not None and b is not None else None,
                                beam_m=c + d if c is not None and d is not None else None, draught_m=_f(r.get("DRAUGHT")),
                                destination=(r.get("DESTINATION") or "").strip() or None,   # empty must not erase a known one
                                eta=_ts(r.get("ETA")) if r.get("ETA") else None))
    return out


def fetch(key: str, mmsis: list[str], interval: int) -> Any:
    """`interval` = oldest position (minutes) worth returning, so a ship with nothing new is not paid for again."""
    query = urllib.parse.urlencode({"userkey": key, "format": "json", "mmsi": ",".join(mmsis), "interval": interval})
    with urllib.request.urlopen(urllib.request.Request(f"{URL}?{query}", headers={"Accept": "application/json"}), timeout=30) as resp:  # noqa: S310 - fixed https URL
        return json.loads(resp.read().decode("utf-8"))


# ------------------------------------------------------------------ which ships, and the monthly credit budget
def targets(now: datetime, stale_minutes: int, limit: int) -> list[str]:
    """MMSIs of Colombo-bound commercial ships whose last position is older than `stale_minutes` (oldest first)."""
    cutoff = now - timedelta(minutes=stale_minutes)
    with session_scope() as db:
        return list(db.scalars(select(Vessel.mmsi).where(
            Vessel.colombo_bound.is_(True), Vessel.is_commercial.is_(True),
            or_(Vessel.position_at.is_(None), Vessel.position_at < cutoff)).order_by(Vessel.position_at.asc().nulls_first()).limit(limit)))


def credits_used(now: datetime | None = None) -> int:
    with session_scope() as db:
        return quota.used(db, SOURCE, now or utcnow())


def _spend(n: int, now: datetime) -> None:
    with session_scope() as db:
        quota.spend(db, SOURCE, KIND, n, now)


def poll_once(writer: FeedWriter, key: str, mmsis: list[str], sat_credits: int, budget_left: int, interval: int,
              now: datetime | None = None, fetcher=fetch) -> int:
    """Ask for as many of `mmsis` as the budget can pay for at the satellite price. Returns the number of updates submitted."""
    now = now or utcnow()
    mmsis = mmsis[:max(0, budget_left // sat_credits)]
    if not mmsis:
        return 0
    payload = fetcher(key, mmsis, interval)
    records = records_of(payload)
    _spend(credits_for(records, sat_credits), now)
    updates = parse_vessels(payload)
    if records and not updates:
        raise ValueError(f"VesselFinder returned {len(records)} records but none were readable; field names may differ")
    for u in updates:
        writer.submit(u)
    writer.note_status("connected")
    return len(updates)


async def run(stop: asyncio.Event, writer: FeedWriter) -> None:
    s = get_settings()
    log.info("VesselFinder poller: Colombo-bound ships unheard for %d min, every %d min, budget %d credits/month",
             s.vesselfinder_stale_minutes, s.vesselfinder_poll_minutes, s.vesselfinder_monthly_budget)
    while not stop.is_set():
        left = s.vesselfinder_monthly_budget - await asyncio.to_thread(credits_used)
        if left < s.vesselfinder_sat_credits:
            writer.note_error(f"Monthly credit budget spent ({s.vesselfinder_monthly_budget - left}/{s.vesselfinder_monthly_budget})",
                              status="quota_exhausted")
        else:
            try:
                ships = await asyncio.to_thread(targets, utcnow(), s.vesselfinder_stale_minutes, s.vesselfinder_max_ships)
                n = await asyncio.to_thread(poll_once, writer, s.vesselfinder_key, ships, s.vesselfinder_sat_credits, left,
                                                       s.vesselfinder_poll_minutes + s.vesselfinder_stale_minutes) if ships else 0
                log.info("VesselFinder poll: %d ship(s) asked, %d update(s)", len(ships), n)
                if not ships:
                    writer.note_status("connected")
            except urllib.error.HTTPError as exc:
                writer.note_error(f"HTTP {exc.code} from VesselFinder", status="degraded")
                log.warning("VesselFinder HTTP %s", exc.code)
            except Exception as exc:  # noqa: BLE001 - keep polling; never log the URL (it contains the key)
                why = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
                writer.note_error(why, status="degraded")
                log.warning("VesselFinder poll failed: %s", why)
        try:
            await asyncio.wait_for(stop.wait(), timeout=s.vesselfinder_poll_minutes * 60)
        except TimeoutError:
            pass
