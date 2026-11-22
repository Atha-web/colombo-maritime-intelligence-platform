"""Health, metadata and data-source status endpoints, plus the live WebSocket."""
from __future__ import annotations

import asyncio
import json
import logging
from collections import defaultdict

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect
from fastapi.encoders import jsonable_encoder
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app import __version__
from app.config import get_settings
from app.db import get_db
from app.deps import TTLCache
from app.geo import APPROACH_RADIUS_NM, PORT_NAME, PORT_REF, PORT_UNLOCODE
from app.middleware import client_ip
from app.models import DataSource
from app.routers.port import build_map_snapshot, map_cache
from app.schemas import LABEL_AIS, LABEL_ESTIMATE, LABEL_INFERRED, LABEL_OFFICIAL
from app.services.ingest import utcnow

log = logging.getLogger(__name__)
router = APIRouter()

DISCLAIMER = ("Informational only. AIS data and platform estimates may be delayed, incomplete or wrong. "
              "Not for navigation, dispatch, or any safety-critical use.")


@router.get("/health", tags=["system"], summary="Liveness probe")
def health() -> dict:
    return {"status": "ok"}


@router.get("/ready", tags=["system"], summary="Readiness probe (checks the database)")
def ready(db: Session = Depends(get_db)) -> dict:
    db.execute(text("SELECT 1"))
    return {"status": "ready", "database": "ok"}


@router.get("/api/v1/meta", tags=["system"], summary="Deployment metadata and label vocabulary")
def meta() -> dict:
    s = get_settings()
    return {
        "name": "Colombo Maritime Intelligence", "version": __version__, "generated_at": utcnow(),
        "feed_mode": s.feed_mode,
        "feed_description": ("Live AIS from aisstream.io within the configured area." if s.feed_mode == "aisstream" else
                             "No live feed attached; showing stored data only."),
        "port": {"name": PORT_NAME, "unlocode": PORT_UNLOCODE, "lat": PORT_REF[0], "lon": PORT_REF[1],
                 "approach_radius_nm": APPROACH_RADIUS_NM},
        "feed_area": s.aisstream_boxes if s.feed_mode == "aisstream" else None,
        "feed_warning": (None if (s.feed_mode == "aisstream" and s.aisstream_api_key) else
                         "The AIS feed is not configured (set AISSTREAM_API_KEY), so no vessels will appear." if s.feed_mode == "aisstream"
                         else "No live feed is attached; only stored data is shown."),
        "stale_after_minutes": s.stale_after_minutes,
        "labels": {"ais": LABEL_AIS, "official": LABEL_OFFICIAL, "inferred": LABEL_INFERRED, "estimate": LABEL_ESTIMATE},
        "disclaimer": DISCLAIMER,
    }


@router.get("/api/v1/model", tags=["system"], summary="Status of the learned ETA model")
def model_status(db: Session = Depends(get_db)) -> dict:
    from sqlalchemy import func

    from app.ml.serve import model_info
    from app.models import PortCall

    s = get_settings()
    done = db.scalar(select(func.count(PortCall.id)).where(PortCall.arrival_actual.is_not(None),
                                                          PortCall.status.in_(("anchorage", "berthed", "departing", "departed")))) or 0
    info = model_info()
    if info:
        return {"deployed": True, "method": f"gbm-eta-{info['version']}", **info, "completed_calls": done}
    return {"deployed": False, "method": "route-aware-distance-speed-v1", "completed_calls": done, "required_calls": s.ml_min_calls,
            "reason": f"Using the physical baseline. A learned model is trained automatically once {s.ml_min_calls} completed "
                      f"Colombo calls are recorded ({done} so far) and only deployed if it beats the baseline on held-out voyages."}


@router.get("/api/v1/sources", tags=["system"], summary="High-level data-source health")
def sources(db: Session = Depends(get_db)) -> dict:
    now = utcnow()
    rows = db.scalars(select(DataSource).order_by(DataSource.name)).all()
    return {"generated_at": now, "sources": [{
        "name": r.name, "kind": r.kind, "status": r.status, "last_success_at": r.last_success_at,
        "last_record_at": r.last_record_at, "records_received": r.records_received, "records_rejected": r.records_rejected,
        "reject_reasons": json.loads(r.reject_reasons or "{}"),
        "recent_error": bool(r.last_error_at and (now - r.last_error_at).total_seconds() < 3600),  # details stay in server logs
    } for r in rows]}


# ---------------------------------------------------------------- WebSocket
_ws_by_ip: dict[str, int] = defaultdict(int)
MAX_WS_PER_IP = 8
PUSH_INTERVAL_S = 5
ws_cache = TTLCache(ttl_s=PUSH_INTERVAL_S - 0.5)


def _encoded_snapshot() -> str:
    return json.dumps({"type": "vessel_positions", **jsonable_encoder(map_cache.get(build_map_snapshot))})


@router.websocket("/ws/v1/vessels")
async def vessel_stream(ws: WebSocket) -> None:
    """Read-only broadcast of the shared map snapshot. Clients fall back to polling /map if this fails."""
    ip = client_ip(ws)  # type: ignore[arg-type]
    if _ws_by_ip[ip] >= MAX_WS_PER_IP:
        await ws.close(code=1013)
        return
    await ws.accept()
    _ws_by_ip[ip] += 1
    try:
        while True:
            await ws.send_text(await asyncio.to_thread(ws_cache.get, _encoded_snapshot))  # encoded once per refresh, not per viewer
            await asyncio.sleep(PUSH_INTERVAL_S)
    except (WebSocketDisconnect, RuntimeError):
        pass
    except Exception:  # noqa: BLE001
        log.exception("WebSocket loop failed")
    finally:
        _ws_by_ip[ip] = max(0, _ws_by_ip[ip] - 1)
