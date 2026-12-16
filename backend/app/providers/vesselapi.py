"""VesselAPI connector: vessels inside a bounding box (https://vesselapi.com, GET /v1/location/vessels/bounding-box).

Free plan = 150 API calls per month, terrestrial AIS only (strongest near coasts and ports). Each poll costs one call per
page, so polling is *budgeted*: calls are counted per calendar month in the database and the poller stops when the
budget is spent. VesselAPI asks to be contacted before its data is shown to your users or republished.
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

from app.config import get_settings
from app.db import session_scope
from app.models import DataSource
from app.services import quota
from app.services.feed import FeedWriter
from app.services.ingest import PositionUpdate, StaticUpdate, utcnow

log = logging.getLogger(__name__)
SOURCE = "VesselAPI"
KIND = "ais_rest"
BASE_URL = "https://api.vesselapi.com"
PATH = "/v1/location/vessels/bounding-box"
PAGE_LIMIT = 50              # API maximum
WINDOW = timedelta(hours=4)  # API maximum time window per call
MAX_SPAN_DEG = 4.0           # lat span + lon span limit documented by VesselAPI


def parse_bbox(text: str) -> tuple[float, float, float, float]:
    """'lonLeft,latBottom,lonRight,latTop' -> floats, validated against the documented size limit."""
    try:
        lon_l, lat_b, lon_r, lat_t = (float(x) for x in text.split(","))
    except ValueError as exc:
        raise ValueError("VESSELAPI_BBOX is empty or invalid; it must be 'lonLeft,latBottom,lonRight,latTop'") from exc
    if not (lon_l < lon_r and lat_b < lat_t):
        raise ValueError("VESSELAPI_BBOX must have lonLeft < lonRight and latBottom < latTop")
    if (lon_r - lon_l) + (lat_t - lat_b) > MAX_SPAN_DEG:
        raise ValueError(f"VESSELAPI_BBOX is too large: latitude span + longitude span must be <= {MAX_SPAN_DEG} degrees")
    return lon_l, lat_b, lon_r, lat_t


def _ts(value: Any) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone(timezone.utc) if dt.tzinfo else None


def parse_positions(payload: dict) -> list[PositionUpdate | StaticUpdate]:
    """VesselPosition items -> normalised updates. Glitch-flagged and unusable rows are dropped."""
    out: list[PositionUpdate | StaticUpdate] = []
    for v in payload.get("vessels") or []:
        if not isinstance(v, dict) or v.get("suspected_glitch"):
            continue
        at, lat, lon = _ts(v.get("timestamp")), v.get("latitude"), v.get("longitude")
        if not v.get("mmsi") or at is None or lat is None or lon is None:
            continue
        mmsi = str(v["mmsi"]).zfill(9)
        name = (v.get("vessel_name") or "").strip() or None
        out.append(PositionUpdate(mmsi=mmsi, lat=float(lat), lon=float(lon), observed_at=at, source=SOURCE,
                                  sog=v.get("sog"), cog=v.get("cog"), heading=v.get("heading"),
                                  nav_status=v.get("nav_status"), name=name))
        imo = str(v.get("imo") or "")
        if len(imo) == 7 or name:
            out.append(StaticUpdate(mmsi=mmsi, source=SOURCE, name=name, imo=imo if len(imo) == 7 else None))
    return out


def fetch_page(key: str, bbox: tuple[float, float, float, float], now: datetime, token: str | None = None) -> dict:
    lon_l, lat_b, lon_r, lat_t = bbox
    params = {"filter.lonLeft": lon_l, "filter.lonRight": lon_r, "filter.latBottom": lat_b, "filter.latTop": lat_t,
              "time.from": (now - WINDOW).strftime("%Y-%m-%dT%H:%M:%SZ"), "time.to": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
              "pagination.limit": PAGE_LIMIT}
    if token:
        params["pagination.nextToken"] = token
    req = urllib.request.Request(f"{BASE_URL}{PATH}?{urllib.parse.urlencode(params)}",
                                 headers={"Authorization": f"Bearer {key}", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 - fixed https base URL
        return json.loads(resp.read().decode("utf-8"))


# ------------------------------------------------------------------ monthly call budget (persisted)
def calls_used(now: datetime | None = None) -> int:
    with session_scope() as db:
        return quota.used(db, SOURCE, now or utcnow())


def _spend(n: int, now: datetime) -> None:
    with session_scope() as db:
        quota.spend(db, SOURCE, KIND, n, now)


def seconds_until_due(interval_s: float, now: datetime) -> float:
    """Time left in the interval since the last call, so restarts (or a crash loop) do not spend the budget."""
    with session_scope() as db:
        row = db.get(DataSource, SOURCE)
        last = row.last_poll_at if row else None
    return 0.0 if last is None else min(interval_s, max(0.0, interval_s - (now - last).total_seconds()))


def poll_once(writer: FeedWriter, key: str, bbox: tuple[float, float, float, float], max_pages: int,
              now: datetime | None = None, fetch=fetch_page) -> int:
    """One budgeted poll. Returns the number of updates submitted. Every HTTP call is counted, even a failed one."""
    now = now or utcnow()
    token: str | None = None
    submitted = 0
    for _ in range(max_pages):
        _spend(1, now)
        payload = fetch(key, bbox, now, token)
        for u in parse_positions(payload):
            writer.submit(u)
            submitted += 1
        token = payload.get("nextToken") or None
        if not token:
            break
    writer.note_status("connected")
    return submitted


async def run(stop: asyncio.Event, writer: FeedWriter) -> None:
    s = get_settings()
    try:
        bbox = parse_bbox(s.vesselapi_bbox)
    except ValueError as exc:
        log.error("VesselAPI disabled: %s", exc)
        writer.note_error(str(exc), status="not_configured")
        return
    interval = s.vesselapi_poll_minutes * 60
    log.info("VesselAPI poller: bbox=%s every %d min, budget %d calls/month", bbox, s.vesselapi_poll_minutes, s.vesselapi_monthly_budget)
    wait = await asyncio.to_thread(seconds_until_due, interval, utcnow())
    if wait:
        log.info("VesselAPI polled recently; next poll in %.0f min", wait / 60)
        try:
            await asyncio.wait_for(stop.wait(), timeout=wait)
        except TimeoutError:
            pass
    while not stop.is_set():
        used = await asyncio.to_thread(calls_used)
        if used + s.vesselapi_max_pages > s.vesselapi_monthly_budget:
            log.warning("VesselAPI monthly budget spent (%d/%d calls); waiting for next month", used, s.vesselapi_monthly_budget)
            writer.note_error(f"Monthly call budget spent ({used}/{s.vesselapi_monthly_budget})", status="quota_exhausted")
        else:
            try:
                n = await asyncio.to_thread(poll_once, writer, s.vesselapi_key, bbox, s.vesselapi_max_pages)
                log.info("VesselAPI poll: %d updates (%d/%d calls used this month)", n, used + 1, s.vesselapi_monthly_budget)
            except urllib.error.HTTPError as exc:
                writer.note_error(f"HTTP {exc.code} from VesselAPI", status="degraded")
                log.warning("VesselAPI HTTP %s", exc.code)
            except Exception as exc:  # noqa: BLE001 - keep polling
                writer.note_error(f"{type(exc).__name__}: {exc}", status="degraded")
                log.warning("VesselAPI poll failed: %s", exc)
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except TimeoutError:
            pass
