"""AISstream.io adapter: live AIS over a server-side WebSocket (the API key never reaches the browser).

Provider contract (docs: https://aisstream.io/documentation):
  * connect to wss://stream.aisstream.io/v0/stream and send the subscription within 3 seconds
  * subscription = {"APIKey", "BoundingBoxes": [[[lat1, lon1], [lat2, lon2]]], "FilterMessageTypes": [...]}
  * no SLA and no replay: persist continuously and reconnect with backoff
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from app.config import get_settings
from app.services.feed import FeedWriter
from app.services.ingest import PositionUpdate, StaticUpdate, utcnow

log = logging.getLogger(__name__)
URL = "wss://stream.aisstream.io/v0/stream"
SOURCE = "AISstream"
POSITION_TYPES = {"PositionReport", "StandardClassBPositionReport", "ExtendedClassBPositionReport"}
SUBSCRIBE_TYPES = [*POSITION_TYPES, "ShipStaticData", "StaticDataReport"]

_TIME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2})(?:\.(\d+))?")


def parse_time_utc(value: Any) -> datetime | None:
    """Parse AISstream MetaData.time_utc, e.g. '2022-12-29 18:22:32.318353 +0000 UTC'.

    The AIS 'Timestamp' field inside a position report is only the UTC *second* (0-59), not an
    epoch, so it must never be used as a full timestamp.
    """
    m = _TIME_RE.match(str(value or ""))
    if not m:
        return None
    frac = (m.group(3) or "0")[:6].ljust(6, "0")
    try:
        return datetime.strptime(f"{m.group(1)} {m.group(2)}.{frac}", "%Y-%m-%d %H:%M:%S.%f").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _num(value: Any) -> float | None:
    try:
        return None if value is None or isinstance(value, bool) else float(value)
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> int | None:
    n = _num(value)
    return None if n is None else int(n)


def _dimensions(dim: Any) -> tuple[float | None, float | None]:
    if not isinstance(dim, dict):
        return None, None
    a, b, c, d = (_num(dim.get(k)) or 0 for k in ("A", "B", "C", "D"))
    return (a + b) or None, (c + d) or None


def _eta(value: Any, now: datetime) -> datetime | None:
    """AIS ETA has no year and uses 0/24/60 as 'not available'; roll to the next sensible occurrence."""
    if not isinstance(value, dict):
        return None
    month, day, hour, minute = (_int(value.get(k)) for k in ("Month", "Day", "Hour", "Minute"))
    if None in (month, day, hour, minute) or not (1 <= month <= 12 and 1 <= day <= 31 and 0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    for year in (now.year, now.year + 1):
        try:
            eta = datetime(year, month, day, hour, minute, tzinfo=timezone.utc)
        except ValueError:
            return None
        if eta >= now - timedelta(days=30):
            return eta
    return None


def parse_message(msg: dict, now: datetime | None = None) -> PositionUpdate | StaticUpdate | None:
    """Translate one AISstream message into the normalised ingestion contract (None = ignore/invalid)."""
    now = now or utcnow()
    mtype = msg.get("MessageType")
    meta = msg.get("MetaData") or {}
    body = (msg.get("Message") or {}).get(mtype) or {}
    mmsi = str(meta.get("MMSI") or body.get("UserID") or "").strip()
    if not mmsi:
        return None

    if mtype in POSITION_TYPES:
        lat = _num(body.get("Latitude", meta.get("latitude")))
        lon = _num(body.get("Longitude", meta.get("longitude")))
        if lat is None or lon is None or lat == 91 or lon == 181:  # 91/181 = "not available"
            return None
        return PositionUpdate(
            mmsi=mmsi, lat=lat, lon=lon, observed_at=parse_time_utc(meta.get("time_utc")) or now, source=SOURCE,
            sog=_num(body.get("Sog")), cog=_num(body.get("Cog")), heading=_int(body.get("TrueHeading")),
            nav_status=_int(body.get("NavigationalStatus")), name=(meta.get("ShipName") or "").strip() or None)

    if mtype == "ShipStaticData":
        length, beam = _dimensions(body.get("Dimension"))
        draught = _num(body.get("MaximumStaticDraught"))
        imo = str(_int(body.get("ImoNumber")) or "")
        return StaticUpdate(
            mmsi=mmsi, source=SOURCE, name=body.get("Name") or meta.get("ShipName"), imo=imo or None,
            callsign=body.get("CallSign"), ship_type=_int(body.get("Type")), length_m=length, beam_m=beam,
            draught_m=draught if draught and 0 < draught < 30 else None,
            destination=body.get("Destination"), eta=_eta(body.get("Eta"), now))

    if mtype == "StaticDataReport":  # Class B: part A carries the name, part B the type/callsign/size
        a, b = body.get("ReportA") or {}, body.get("ReportB") or {}
        length, beam = _dimensions(b.get("Dimension"))
        return StaticUpdate(mmsi=mmsi, source=SOURCE, name=a.get("Name") or meta.get("ShipName"),
                            callsign=b.get("CallSign"), ship_type=_int(b.get("ShipType")), length_m=length, beam_m=beam)
    return None


CONFIRMATION_TIMEOUT_S = 10.0


def _handle(raw: str | bytes, writer: FeedWriter) -> bool:
    """Route one raw stream frame. Returns True if it was the SubscriptionConfirmation."""
    try:
        payload = json.loads(raw)
    except (ValueError, TypeError):
        writer.reject("unparseable_json")
        return False
    if "error" in payload:  # e.g. invalid API key; surfaced on the status page
        raise RuntimeError(f"AISstream error: {str(payload['error'])[:200]}")
    if payload.get("MessageType") == "SubscriptionConfirmation":
        # Not a data record. Quickstart: check that compression was negotiated (needed from September 2026).
        compression = ((payload.get("Message") or {}).get("CompressionEnabled"))
        log.info("AISstream subscription confirmed (compression=%s)", compression)
        if compression is False:
            log.warning("AISstream did not enable permessage-deflate; uncompressed connections get bandwidth limits from Sept 2026")
        return True
    update = parse_message(payload)
    if update is None:
        writer.reject("unusable_message")  # no MMSI, position "not available", or a message type we don't use
    else:
        writer.submit(update)
    return False


async def run(stop: asyncio.Event, writer: FeedWriter) -> None:
    """Consume the stream until `stop` is set, reconnecting with exponential backoff."""
    from websockets.asyncio.client import connect  # imported lazily: only needed in live mode

    settings = get_settings()
    if not settings.aisstream_api_key:
        log.error("FEED_MODE=aisstream but AISSTREAM_API_KEY is empty; AIS ingestion is disabled")
        writer.note_error("AISSTREAM_API_KEY is not configured", status="not_configured")
        return
    subscription = {"APIKey": settings.aisstream_api_key, "BoundingBoxes": settings.aisstream_boxes,
                    "FilterMessageTypes": SUBSCRIBE_TYPES}
    attempt = 0
    while not stop.is_set():
        try:
            async with connect(URL, ping_interval=20, ping_timeout=20, max_size=2**22, open_timeout=15) as ws:
                await ws.send(json.dumps(subscription))
                log.info("Connected to AISstream, boxes=%s", settings.aisstream_boxes)
                # Quickstart: a valid subscription is always answered with a SubscriptionConfirmation; an invalid one
                # gets no reply at all. Wait briefly so a bad key or box is reported instead of looking like silence.
                try:
                    first = await asyncio.wait_for(ws.recv(), timeout=CONFIRMATION_TIMEOUT_S)
                except TimeoutError as exc:
                    raise RuntimeError("No SubscriptionConfirmation from AISstream; check the API key and bounding boxes") from exc
                confirmed = _handle(first, writer)
                attempt = 0
                if confirmed:
                    writer.note_status("connected")
                async for raw in ws:
                    if stop.is_set():
                        break
                    _handle(raw, writer)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - reconnect on anything
            attempt += 1
            delay = min(60.0, 2 ** min(attempt, 6)) + random.uniform(0, 2)
            log.warning("AISstream disconnected (%s); retrying in %.0fs", type(exc).__name__, delay)
            writer.note_error(f"{type(exc).__name__}: {exc}")
            try:
                await asyncio.wait_for(stop.wait(), timeout=delay)
            except TimeoutError:
                pass
