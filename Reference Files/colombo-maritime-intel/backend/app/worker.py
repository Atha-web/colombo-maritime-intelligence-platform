"""AISstream consumer. Defaults to a Colombo-area box, not a worldwide firehose."""
from __future__ import annotations

import asyncio
import json
import logging
import random
from datetime import datetime, timezone

import websockets
from sqlalchemy import text

from app.config import settings
from app.db import engine

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("aisstream-worker")
URL = "wss://stream.aisstream.io/v0/stream"


def _timestamp_from_ais(value: int | None) -> datetime:
    if value is not None and 0 <= value <= 2_147_483_647:
        try:
            return datetime.fromtimestamp(value, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            pass
    return datetime.now(timezone.utc)


def _is_commercial_ais_type(code: int | None) -> bool:
    return code is not None and (30 <= code <= 33 or 35 <= code <= 39 or 60 <= code <= 99)


def _persist_static(message: dict) -> None:
    metadata = message.get("MetaData") or {}
    envelope = message.get("Message") or {}
    body = envelope.get(message.get("MessageType") or "") or {}
    mmsi = str(metadata.get("MMSI") or body.get("UserID") or "").strip()
    if not mmsi:
        return
    raw_type = body.get("Type", body.get("ShipType"))
    try:
        ship_type = int(raw_type) if raw_type is not None else None
    except (TypeError, ValueError):
        ship_type = None
    name = (metadata.get("ShipName") or body.get("Name") or "").strip()
    commercial = _is_commercial_ais_type(ship_type)
    if 60 <= (ship_type or -1) <= 69:
        vessel_type = "Passenger vessel"
    elif 70 <= (ship_type or -1) <= 79:
        vessel_type = "Cargo vessel"
    elif 80 <= (ship_type or -1) <= 89:
        vessel_type = "Tanker"
    elif 90 <= (ship_type or -1) <= 99:
        vessel_type = "Other commercial vessel"
    elif 30 <= (ship_type or -1) <= 39:
        vessel_type = "Fishing vessel"
    else:
        vessel_type = "Unknown"

    with engine.begin() as conn:
        existing = conn.execute(text("SELECT id FROM vessels WHERE mmsi=:mmsi ORDER BY id LIMIT 1"), {"mmsi": mmsi}).mappings().first()
        if existing:
            conn.execute(text("""
                UPDATE vessels SET
                    name=CASE WHEN :name <> '' THEN :name ELSE name END,
                    ais_ship_type=COALESCE(:ship_type, ais_ship_type),
                    is_commercial=CASE WHEN :ship_type IS NULL THEN is_commercial ELSE :commercial END,
                    vessel_type=CASE WHEN :vessel_type <> 'Unknown' THEN :vessel_type ELSE vessel_type END,
                    updated_at=NOW()
                WHERE id=:id
            """), {"name": name, "ship_type": ship_type, "commercial": commercial, "vessel_type": vessel_type, "id": existing["id"]})
        else:
            conn.execute(text("""
                INSERT INTO vessels (mmsi, name, vessel_type, ais_ship_type, is_commercial, source, last_seen_at)
                VALUES (:mmsi, :name, :vessel_type, :ship_type, :commercial, 'AISstream static data', NOW())
            """), {"mmsi": mmsi, "name": name or "UNKNOWN VESSEL", "vessel_type": vessel_type, "ship_type": ship_type, "commercial": commercial})


def _persist_position(message: dict) -> None:
    metadata = message.get("MetaData") or {}
    envelope = message.get("Message") or {}
    msg_type = message.get("MessageType") or ""
    body = envelope.get(msg_type) or {}
    mmsi = str(metadata.get("MMSI") or body.get("UserID") or "").strip()
    if not mmsi:
        return

    lat = body.get("Latitude", metadata.get("Latitude"))
    lon = body.get("Longitude", metadata.get("Longitude"))
    # Only persist decoded position messages in this worker. Static data should be
    # processed by an additional static-data handler when the feed subscription includes it.
    if lat is None or lon is None:
        return
    try:
        lat, lon = float(lat), float(lon)
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return
    except (TypeError, ValueError):
        return

    name = (metadata.get("ShipName") or "UNKNOWN VESSEL").strip()
    speed = body.get("Sog")
    course = body.get("Cog")
    heading = body.get("TrueHeading")
    navstat = body.get("NavigationalStatus")
    observed_at = _timestamp_from_ais(body.get("Timestamp"))
    source = "AISstream"

    with engine.begin() as conn:
        vessel = conn.execute(text("SELECT id FROM vessels WHERE mmsi=:mmsi ORDER BY id LIMIT 1"), {"mmsi": mmsi}).mappings().first()
        if vessel:
            vessel_id = vessel["id"]
            conn.execute(text("""
                UPDATE vessels SET
                    name = CASE WHEN :name <> 'UNKNOWN VESSEL' THEN :name ELSE name END,
                    last_seen_at=NOW(), last_position_at=:observed_at, source=:source,
                    updated_at=NOW()
                WHERE id=:id
            """), {"name": name, "observed_at": observed_at, "source": source, "id": vessel_id})
        else:
            new = conn.execute(text("""
                INSERT INTO vessels (mmsi, name, vessel_type, is_commercial, source, last_seen_at, last_position_at)
                VALUES (:mmsi, :name, 'Unknown', FALSE, :source, NOW(), :observed_at)
                RETURNING id
            """), {"mmsi": mmsi, "name": name, "source": source, "observed_at": observed_at}).mappings().first()
            vessel_id = new["id"]

        conn.execute(text("""
            INSERT INTO ais_positions
                (vessel_id, mmsi, latitude, longitude, position, speed_knots, course_deg,
                 heading_deg, navigation_status, observed_at, source, raw_message)
            VALUES
                (:vessel_id, :mmsi, :lat, :lon,
                 ST_SetSRID(ST_MakePoint(:lon, :lat),4326)::geography,
                 :speed, :course, :heading, :navstat, :observed_at, :source, CAST(:raw AS JSONB))
            ON CONFLICT (mmsi, observed_at, source) DO NOTHING
        """), {
            "vessel_id": vessel_id, "mmsi": mmsi, "lat": lat, "lon": lon,
            "speed": speed, "course": course,
            "heading": heading if isinstance(heading, int) and heading <= 359 else None,
            "navstat": navstat, "observed_at": observed_at, "source": source,
            "raw": json.dumps(message),
        })
        conn.execute(text("""
            UPDATE data_sources SET status='connected', last_success_at=NOW(),
                last_record_at=NOW(), records_received=records_received+1, updated_at=NOW()
            WHERE source_name='AISstream'
        """))


async def run() -> None:
    if not settings.aisstream_api_key:
        logger.error("AISSTREAM_API_KEY is not configured. Worker will exit.")
        return

    attempt = 0
    while True:
        try:
            async with websockets.connect(URL, compression="deflate", ping_interval=20, ping_timeout=20, max_size=2**22) as ws:
                subscription = {
                    "APIKey": settings.aisstream_api_key,
                    "BoundingBoxes": settings.aisstream_bounding_boxes,
                    "FilterMessageTypes": ["PositionReport", "StandardClassBPositionReport", "ExtendedClassBPositionReport", "ShipStaticData"],
                }
                await ws.send(json.dumps(subscription))
                logger.info("Connected to AISstream with configured bounding boxes: %s", settings.aisstream_bounding_boxes)
                attempt = 0
                async for raw in ws:
                    try:
                        if isinstance(raw, bytes):
                            raw = raw.decode("utf-8")
                        payload = json.loads(raw)
                        if payload.get("MessageType") == "SubscriptionConfirmation":
                            logger.info("AISstream subscription accepted")
                            continue
                        if payload.get("MessageType") in {"PositionReport", "StandardClassBPositionReport", "ExtendedClassBPositionReport"}:
                            _persist_position(payload)
                        elif payload.get("MessageType") == "ShipStaticData":
                            _persist_static(payload)
                    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
                        logger.exception("Unable to process AIS message")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            attempt += 1
            delay = min(60.0, 2 ** min(attempt, 6)) + random.uniform(0, 2)
            logger.warning("AISstream disconnected (%s); reconnecting in %.1fs", exc, delay)
            with engine.begin() as conn:
                conn.execute(text("UPDATE data_sources SET status='degraded', last_error=:err, last_error_at=NOW(), updated_at=NOW() WHERE source_name='AISstream'"), {"err": str(exc)[:1000]})
            await asyncio.sleep(delay)


if __name__ == "__main__":
    asyncio.run(run())
