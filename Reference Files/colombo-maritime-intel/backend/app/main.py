from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.encoders import jsonable_encoder
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import settings
from app.db import engine, get_db
from app.prediction import baseline_eta
from app.providers import MarineTrafficClient, ProviderError, VesselFinderClient

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("colombo-maritime-api")

app = FastAPI(
    title="Colombo Maritime Intelligence API",
    version="0.1.0",
    description="Public vessel discovery and Colombo port monitoring API. Demo positions are explicitly marked.",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list or ["http://localhost:3000"],
    allow_credentials=False,
    allow_methods=["GET", "OPTIONS"],
    allow_headers=["*"],
)


@app.get("/health")
def health(db: Session = Depends(get_db)) -> dict[str, Any]:
    db.execute(text("SELECT 1"))
    return {"status": "ok", "database": "connected", "environment": settings.app_env}


def _upsert_provider_record(db: Session, item: dict[str, Any]) -> None:
    if not item.get("name"):
        return

    # Bind only the columns used by the SQL statements. Provider payloads also
    # contain display-only and prediction fields that must not leak into SQL binds.
    values = {
        "imo": item.get("imo"),
        "mmsi": item.get("mmsi"),
        "name": item.get("name"),
        "callsign": item.get("callsign"),
        "vessel_type": item.get("vessel_type"),
        "ais_ship_type": item.get("ais_ship_type"),
        "flag": item.get("flag"),
        "is_commercial": item.get("is_commercial"),
        "source": item.get("source") or "external provider",
    }
    vessel = None
    if values["imo"]:
        vessel = db.execute(
            text("SELECT id FROM vessels WHERE imo = :imo ORDER BY id LIMIT 1"),
            {"imo": values["imo"]},
        ).mappings().first()
    if vessel is None and values["mmsi"]:
        vessel = db.execute(
            text("SELECT id FROM vessels WHERE mmsi = :mmsi ORDER BY id LIMIT 1"),
            {"mmsi": values["mmsi"]},
        ).mappings().first()

    if vessel:
        vessel_id = vessel["id"]
        db.execute(text("""
            UPDATE vessels SET
                imo = COALESCE(:imo, imo), mmsi = COALESCE(:mmsi, mmsi),
                name = COALESCE(:name, name), callsign = COALESCE(:callsign, callsign),
                vessel_type = COALESCE(:vessel_type, vessel_type), flag = COALESCE(:flag, flag),
                ais_ship_type = COALESCE(:ais_ship_type, ais_ship_type),
                is_commercial = COALESCE(:is_commercial, is_commercial),
                source = :source, last_seen_at = NOW(), updated_at = NOW()
            WHERE id = :id
        """), {**values, "id": vessel_id})
    else:
        row = db.execute(text("""
            INSERT INTO vessels (imo, mmsi, name, callsign, vessel_type, ais_ship_type, flag, is_commercial, source, last_seen_at)
            VALUES (:imo, :mmsi, :name, :callsign, :vessel_type, :ais_ship_type, :flag, :is_commercial, :source, NOW())
            RETURNING id
        """), values).mappings().first()
        vessel_id = row["id"]

    if item.get("latitude") is not None and item.get("longitude") is not None:
        observed_at = item.get("observed_at") or datetime.now(timezone.utc)
        if isinstance(observed_at, str):
            observed_at = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
            if observed_at.tzinfo is None:
                observed_at = observed_at.replace(tzinfo=timezone.utc)
        position_values = {
            "vessel_id": vessel_id,
            "mmsi": values["mmsi"],
            "latitude": item["latitude"],
            "longitude": item["longitude"],
            "speed_knots": item.get("speed_knots"),
            "course": item.get("course"),
            "heading": item.get("heading"),
            "destination": item.get("destination"),
            "reported_eta": item.get("reported_eta"),
            "observed_at": observed_at,
            "source": values["source"],
        }
        db.execute(text("""
            INSERT INTO ais_positions
                (vessel_id, mmsi, latitude, longitude, position, speed_knots, course_deg,
                 heading_deg, destination, reported_eta, observed_at, source)
            VALUES
                (:vessel_id, :mmsi, :latitude, :longitude,
                 ST_SetSRID(ST_MakePoint(:longitude, :latitude), 4326)::geography,
                 :speed_knots, :course, :heading, :destination, :reported_eta, :observed_at, :source)
            ON CONFLICT (mmsi, observed_at, source) DO NOTHING
        """), position_values)
        db.execute(text("UPDATE vessels SET last_position_at = :observed_at WHERE id = :id"),
                   {"observed_at": observed_at, "id": vessel_id})


def _get_cached_provider_search(db: Session, provider: str, query: str) -> list[dict[str, Any]] | None:
    cached = db.execute(text("""
        SELECT payload FROM provider_search_cache
        WHERE provider=:provider AND normalized_query=:query AND expires_at > NOW()
    """), {"provider": provider, "query": query.casefold().strip()}).mappings().first()
    if not cached:
        return None
    payload = cached["payload"]
    return payload if isinstance(payload, list) else None


def _save_provider_search(db: Session, provider: str, query: str, results: list[dict[str, Any]], ttl_hours: int = 12) -> None:
    # Search results are cached to limit public abuse of paid, credit-based APIs.
    db.execute(text("""
        INSERT INTO provider_search_cache (provider, normalized_query, payload, fetched_at, expires_at)
        VALUES (:provider, :query, CAST(:payload AS JSONB), NOW(), NOW() + (:ttl_hours * INTERVAL '1 hour'))
        ON CONFLICT (provider, normalized_query) DO UPDATE SET
            payload=EXCLUDED.payload, fetched_at=NOW(), expires_at=EXCLUDED.expires_at
    """), {"provider": provider, "query": query.casefold().strip(),
          "payload": json.dumps(results, default=str), "ttl_hours": ttl_hours})


def _vessel_query(db: Session, identifier: str) -> dict[str, Any] | None:
    return db.execute(text("""
        SELECT v.id, v.imo, v.mmsi, v.name, v.callsign, v.vessel_type, v.flag,
               v.is_demo, v.source, v.last_seen_at, v.last_position_at,
               lp.latitude, lp.longitude, lp.speed_knots, lp.course_deg, lp.heading_deg,
               lp.navigation_status, lp.destination, lp.reported_eta, lp.observed_at,
               lp.source AS position_source
        FROM vessels v
        LEFT JOIN vessel_latest_positions lp ON lp.vessel_id = v.id
        WHERE (v.imo = :identifier OR v.mmsi = :identifier OR LOWER(v.name) = LOWER(:identifier))
          AND (:include_demo = TRUE OR v.is_demo = FALSE)
        ORDER BY v.last_position_at DESC NULLS LAST
        LIMIT 1
    """), {"identifier": identifier, "include_demo": settings.demo_mode}).mappings().first()


@app.get("/api/v1/dashboard/summary")
def dashboard_summary(db: Session = Depends(get_db)) -> dict[str, Any]:
    row = db.execute(text("""
        SELECT
          (SELECT COUNT(*) FROM port_calls pc JOIN ports p ON p.id=pc.port_id
             WHERE p.unlocode='LKCMB' AND pc.status='expected' AND COALESCE(pc.eta_predicted, pc.eta_reported) >= NOW() AND (:include_demo = TRUE OR pc.is_demo = FALSE)) AS expected_arrivals,
          (SELECT COUNT(*) FROM port_calls pc JOIN ports p ON p.id=pc.port_id
             WHERE p.unlocode='LKCMB' AND pc.status='anchorage' AND (:include_demo = TRUE OR pc.is_demo = FALSE)) AS at_anchorage,
          (SELECT COUNT(*) FROM port_calls pc JOIN ports p ON p.id=pc.port_id
             WHERE p.unlocode='LKCMB' AND pc.status='berthed' AND (:include_demo = TRUE OR pc.is_demo = FALSE)) AS berthed,
          (SELECT COUNT(*) FROM port_calls pc JOIN ports p ON p.id=pc.port_id
             WHERE p.unlocode='LKCMB' AND pc.departure_actual >= NOW() - INTERVAL '24 hours' AND (:include_demo = TRUE OR pc.is_demo = FALSE)) AS departed_24h,
          (SELECT COUNT(*) FROM port_calls pc JOIN ports p ON p.id=pc.port_id
             WHERE p.unlocode='LKCMB' AND pc.departure_actual IS NULL AND pc.departure_predicted >= NOW() AND (:include_demo = TRUE OR pc.is_demo = FALSE)) AS expected_departures,
          (SELECT COUNT(DISTINCT lp.vessel_id) FROM vessel_latest_positions lp JOIN vessels v ON v.id=lp.vessel_id WHERE (:include_demo = TRUE OR v.is_demo = FALSE)) AS tracked_vessels,
          (SELECT MAX(lp.observed_at) FROM vessel_latest_positions lp JOIN vessels v ON v.id=lp.vessel_id WHERE (:include_demo = TRUE OR v.is_demo = FALSE)) AS latest_ais_at
    """), {"include_demo": settings.demo_mode}).mappings().one()
    return {
        "expected_arrivals": row["expected_arrivals"],
        "at_anchorage": row["at_anchorage"],
        "berthed": row["berthed"],
        "departed_24h": row["departed_24h"],
        "expected_departures": row["expected_departures"],
        "tracked_vessels": row["tracked_vessels"],
        "latest_ais_at": row["latest_ais_at"],
        "demo_mode": settings.demo_mode,
        "port": "Colombo",
        "port_unlocode": "LKCMB",
    }


@app.get("/api/v1/vessels/search")
def search_vessels(q: str = Query(min_length=2, max_length=80), limit: int = Query(default=20, ge=1, le=50), db: Session = Depends(get_db)) -> dict[str, Any]:
    query = q.strip()
    if len(query) < 2:
        raise HTTPException(status_code=422, detail="Enter at least two non-space characters")
    source = "database"

    # Global name search is provided by MarineTraffic when licensed access is
    # configured. VesselFinder lookup is available for IMO/MMSI identifiers.
    if settings.marinetraffic_api_key:
        cached = _get_cached_provider_search(db, "MarineTraffic", query)
        if cached is not None:
            provider_results = cached
            source = "MarineTraffic cache + database"
        else:
            try:
                provider_results = MarineTrafficClient().search(query)
                _save_provider_search(db, "MarineTraffic", query, provider_results)
                db.commit()
                source = "MarineTraffic + database"
            except Exception as exc:
                logger.warning("MarineTraffic search failed: %s", exc)
                provider_results = []
                source = "database (external provider unavailable)"
        for item in provider_results:
            _upsert_provider_record(db, item)
        if provider_results:
            db.commit()

    elif query.isdigit() and settings.vesselfinder_api_key:
        cached = _get_cached_provider_search(db, "VesselFinder", query)
        if cached is not None:
            provider_results = cached
            source = "VesselFinder cache + database"
        else:
            try:
                provider_results = VesselFinderClient().vessel_lookup(query)
                _save_provider_search(db, "VesselFinder", query, provider_results)
                db.commit()
                source = "VesselFinder + database"
            except Exception as exc:
                logger.warning("VesselFinder lookup failed: %s", exc)
                provider_results = []
                source = "database (external provider unavailable)"
        for item in provider_results:
            _upsert_provider_record(db, item)
        if provider_results:
            db.commit()

    rows = db.execute(text("""
        SELECT v.imo, v.mmsi, v.name, v.vessel_type, v.flag, v.is_demo,
               lp.latitude, lp.longitude, lp.speed_knots, lp.destination,
               lp.observed_at, lp.source AS position_source
        FROM vessels v
        LEFT JOIN vessel_latest_positions lp ON lp.vessel_id = v.id
        WHERE (v.name ILIKE :pattern OR v.imo = :query OR v.mmsi = :query)
          AND v.is_commercial = TRUE
          AND (:include_demo = TRUE OR v.is_demo = FALSE)
        ORDER BY CASE WHEN LOWER(v.name) = LOWER(:query) THEN 0 ELSE 1 END,
                 v.last_position_at DESC NULLS LAST
        LIMIT :limit
    """), {"pattern": f"%{query}%", "query": query, "limit": limit,
          "include_demo": settings.demo_mode}).mappings().all()
    return {"query": query, "source": source, "results": [dict(r) for r in rows]}


@app.get("/api/v1/vessels/{identifier}")
def vessel_detail(identifier: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    vessel = _vessel_query(db, identifier)
    lookup_identifier = identifier
    if vessel is not None and not vessel.get("latitude") and settings.vesselfinder_api_key:
        lookup_identifier = vessel.get("imo") or vessel.get("mmsi") or identifier
    if (vessel is None or not vessel.get("latitude")) and settings.vesselfinder_api_key and lookup_identifier.isdigit():
        try:
            for item in VesselFinderClient().vessel_lookup(lookup_identifier):
                _upsert_provider_record(db, item)
            db.commit()
            vessel = _vessel_query(db, identifier)
        except Exception as exc:
            logger.warning("VesselFinder detail lookup failed: %s", exc)
    if vessel is None:
        raise HTTPException(status_code=404, detail="Vessel not found in the available data sources")
    result = dict(vessel)
    result["position_is_stale"] = bool(result.get("observed_at") and (datetime.now(timezone.utc) - result["observed_at"].replace(tzinfo=timezone.utc) if result["observed_at"].tzinfo is None else datetime.now(timezone.utc) - result["observed_at"]).total_seconds() > 1800)
    return result


@app.get("/api/v1/vessels/{identifier}/positions")
def vessel_positions(identifier: str, limit: int = Query(default=100, ge=1, le=1000), db: Session = Depends(get_db)) -> dict[str, Any]:
    vessel = db.execute(text("SELECT id FROM vessels WHERE (imo=:identifier OR mmsi=:identifier OR LOWER(name)=LOWER(:identifier)) AND (:include_demo=TRUE OR is_demo=FALSE) ORDER BY id LIMIT 1"), {"identifier": identifier, "include_demo": settings.demo_mode}).mappings().first()
    if not vessel:
        raise HTTPException(status_code=404, detail="Vessel not found")
    rows = db.execute(text("""
        SELECT latitude, longitude, speed_knots, course_deg, heading_deg, destination,
               observed_at, source
        FROM ais_positions WHERE vessel_id=:vessel_id
        ORDER BY observed_at DESC LIMIT :limit
    """), {"vessel_id": vessel["id"], "limit": limit}).mappings().all()
    return {"positions": [dict(r) for r in rows]}


@app.get("/api/v1/vessels/{identifier}/eta")
def vessel_eta(identifier: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    vessel = _vessel_query(db, identifier)
    if not vessel:
        raise HTTPException(status_code=404, detail="Vessel not found")
    if vessel["latitude"] is None or vessel["longitude"] is None:
        raise HTTPException(status_code=409, detail="No position is available for this vessel")
    destination = (vessel.get("destination") or "").upper()
    official_call = db.execute(text("""
        SELECT 1 FROM port_calls pc JOIN ports p ON p.id=pc.port_id
        WHERE p.unlocode='LKCMB' AND pc.vessel_id=(SELECT id FROM vessels WHERE imo=:imo OR mmsi=:mmsi OR LOWER(name)=LOWER(:name) ORDER BY id LIMIT 1)
          AND pc.departure_actual IS NULL LIMIT 1
    """), {"imo": vessel["imo"], "mmsi": vessel["mmsi"], "name": vessel["name"]}).first()
    if "COLOMBO" not in destination and "LKCMB" not in destination and not official_call:
        return {"imo": vessel["imo"], "mmsi": vessel["mmsi"], "name": vessel["name"], "available": False,
                "reason": "No Colombo destination or active Colombo port-call record is available. A Colombo ETA is not inferred for this vessel."}
    eta = baseline_eta(vessel["latitude"], vessel["longitude"], float(vessel["speed_knots"]) if vessel["speed_knots"] is not None else None)
    return {"imo": vessel["imo"], "mmsi": vessel["mmsi"], "name": vessel["name"], **eta}


@app.get("/api/v1/port/colombo/map")
def colombo_map(db: Session = Depends(get_db)) -> dict[str, Any]:
    rows = db.execute(text("""
        SELECT v.imo, v.mmsi, v.name, v.vessel_type, v.flag, v.is_demo,
               lp.latitude, lp.longitude, lp.speed_knots, lp.course_deg,
               lp.destination, lp.observed_at, lp.source
        FROM vessel_latest_positions lp
        JOIN vessels v ON v.id=lp.vessel_id
        WHERE v.is_commercial = TRUE AND (:include_demo = TRUE OR v.is_demo = FALSE)
        ORDER BY lp.observed_at DESC
        LIMIT 500
    """), {"include_demo": settings.demo_mode}).mappings().all()
    return {"vessels": [dict(r) for r in rows], "demo_mode": settings.demo_mode}


@app.get("/api/v1/port/colombo/arrivals")
def colombo_arrivals(limit: int = Query(default=100, ge=1, le=300), db: Session = Depends(get_db)) -> dict[str, Any]:
    rows = db.execute(text("""
        SELECT v.imo, v.mmsi, v.name, v.vessel_type, v.flag,
               pc.eta_reported, pc.eta_predicted, pc.arrival_actual,
               pc.berth_time_predicted, pc.berth_time_actual,
               pc.departure_predicted, pc.departure_actual,
               pc.terminal_name, pc.status, pc.source, pc.is_demo
        FROM port_calls pc
        JOIN vessels v ON v.id=pc.vessel_id
        JOIN ports p ON p.id=pc.port_id
        WHERE p.unlocode='LKCMB' AND v.is_commercial=TRUE
          AND (:include_demo=TRUE OR (v.is_demo=FALSE AND pc.is_demo=FALSE))
        ORDER BY COALESCE(pc.eta_predicted, pc.eta_reported, pc.arrival_actual) NULLS LAST
        LIMIT :limit
    """), {"limit": limit, "include_demo": settings.demo_mode}).mappings().all()
    return {"port": "Colombo", "unlocode": "LKCMB", "arrivals": [dict(r) for r in rows]}


@app.get("/api/v1/port/colombo/departures")
def colombo_departures(limit: int = Query(default=100, ge=1, le=300), db: Session = Depends(get_db)) -> dict[str, Any]:
    rows = db.execute(text("""
        SELECT v.imo, v.mmsi, v.name, v.vessel_type, v.flag,
               pc.terminal_name, pc.departure_predicted, pc.departure_actual,
               pc.berth_time_actual, pc.status, pc.source, pc.is_demo
        FROM port_calls pc
        JOIN vessels v ON v.id=pc.vessel_id
        JOIN ports p ON p.id=pc.port_id
        WHERE p.unlocode='LKCMB' AND v.is_commercial=TRUE
          AND (pc.departure_predicted >= NOW() OR pc.departure_actual >= NOW() - INTERVAL '24 hours')
          AND (:include_demo=TRUE OR (v.is_demo=FALSE AND pc.is_demo=FALSE))
        ORDER BY COALESCE(pc.departure_predicted, pc.departure_actual) NULLS LAST
        LIMIT :limit
    """), {"limit": limit, "include_demo": settings.demo_mode}).mappings().all()
    return {"port": "Colombo", "unlocode": "LKCMB", "departures": [dict(r) for r in rows]}


@app.get("/api/v1/port/colombo/berths")
def colombo_berths(db: Session = Depends(get_db)) -> dict[str, Any]:
    rows = db.execute(text("""
        SELECT b.berth_code, b.berth_name, b.terminal_name, b.length_m,
               b.max_draught_m, b.is_active,
               v.imo, v.mmsi, v.name AS vessel_name,
               pc.status AS port_call_status, pc.berth_time_actual,
               pc.departure_predicted, pc.departure_actual,
               b.data_source
        FROM berths b
        JOIN ports p ON p.id=b.port_id
        LEFT JOIN port_calls pc ON pc.berth_id=b.id
          AND pc.departure_actual IS NULL
          AND pc.status IN ('assigned', 'berthed', 'alongside')
        LEFT JOIN vessels v ON v.id=pc.vessel_id
        WHERE p.unlocode='LKCMB' AND b.is_active=TRUE
        ORDER BY b.terminal_name, b.berth_code
    """)).mappings().all()
    return {"port": "Colombo", "berths": [dict(r) for r in rows],
            "note": "Berth occupancy is only authoritative when populated from an authorized SLPA or terminal data source."}


@app.get("/api/v1/data-sources")
def data_sources(db: Session = Depends(get_db)) -> dict[str, Any]:
    rows = db.execute(text("SELECT source_name, source_type, status, last_success_at, last_error_at, last_error, last_record_at, records_received FROM data_sources ORDER BY source_name")).mappings().all()
    return {"sources": [dict(r) for r in rows]}


_ws_snapshot_cache: list[dict[str, Any]] = []
_ws_snapshot_at = 0.0
_ws_snapshot_lock = asyncio.Lock()


async def _shared_vessel_snapshot() -> list[dict[str, Any]]:
    """Refresh one shared in-process snapshot every 10 seconds for all clients."""
    global _ws_snapshot_cache, _ws_snapshot_at
    async with _ws_snapshot_lock:
        now = time.monotonic()
        if now - _ws_snapshot_at >= 10:
            with engine.connect() as conn:
                rows = conn.execute(text("""
                    SELECT v.imo, v.mmsi, v.name, v.vessel_type, v.flag, v.is_demo,
                           lp.latitude, lp.longitude, lp.speed_knots, lp.course_deg,
                           lp.destination, lp.observed_at, lp.source
                    FROM vessel_latest_positions lp JOIN vessels v ON v.id=lp.vessel_id
                    WHERE (:include_demo=TRUE OR v.is_demo=FALSE)
                    ORDER BY lp.observed_at DESC LIMIT 500
                """), {"include_demo": settings.demo_mode}).mappings().all()
            _ws_snapshot_cache = jsonable_encoder([dict(row) for row in rows])
            _ws_snapshot_at = now
    return _ws_snapshot_cache


@app.websocket("/ws/v1/vessels")
async def vessel_updates(websocket: WebSocket):
    """Read-only shared broadcast endpoint; updates the snapshot every 10 seconds."""
    await websocket.accept()
    try:
        while True:
            await websocket.send_json({"type": "vessel_positions", "data": await _shared_vessel_snapshot()})
            await asyncio.sleep(15)
    except WebSocketDisconnect:
        logger.info("WebSocket client disconnected")
    except Exception:
        logger.exception("WebSocket update loop failed")
        try:
            await websocket.close(code=1011)
        except Exception:
            pass
