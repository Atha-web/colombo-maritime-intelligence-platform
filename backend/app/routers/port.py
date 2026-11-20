"""Colombo port monitoring endpoints (PRD 5.4, 5.5)."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from statistics import mean

from fastapi import APIRouter, Depends, Query
from fastapi.encoders import jsonable_encoder
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.config import get_settings
from app.db import SessionLocal, get_db
from app.deps import (TTLCache, active_call_status, map_recency_filter, map_vessel_filter, public_call_filter,
                      public_vessel_filter)
from app.geo import APPROACH_RADIUS_NM, GEOFENCES, PORT_NAME, PORT_REF, PORT_UNLOCODE
from app.models import PortCall, Prediction, Vessel
from app.schemas import CallsResponse, MapResponse, MapVessel, Summary
from app.services.ingest import utcnow
from app.services.lifecycle import ACTIVE
from app.services.presenters import is_stale, port_call_out

router = APIRouter(prefix="/api/v1/port/colombo", tags=["port"])
FAR_FUTURE = datetime(9999, 1, 1, tzinfo=timezone.utc)


def _load_calls(db: Session, *conds, limit: int = 200) -> list[PortCall]:
    stmt = (select(PortCall).join(Vessel, Vessel.id == PortCall.vessel_id).options(joinedload(PortCall.vessel))
            .where(*public_vessel_filter(), *public_call_filter(), *conds))
    return list(db.scalars(stmt.limit(limit)).unique().all())


def _respond(calls: list[PortCall], now: datetime) -> CallsResponse:
    return CallsResponse(generated_at=now, count=len(calls), calls=[port_call_out(c, now) for c in calls])


def _first(*values: datetime | None) -> datetime:
    return next((v for v in values if v is not None), FAR_FUTURE)


# ---------------------------------------------------------------- map snapshot (shared with the WebSocket)
def build_map_snapshot() -> dict:
    now = utcnow()
    with SessionLocal() as db:
        rows = db.scalars(select(Vessel).where(*map_vessel_filter(), Vessel.position_at.is_not(None),
                                               map_recency_filter(now))
                          .order_by(Vessel.colombo_bound.desc(), Vessel.lk_port.is_not(None).desc(), Vessel.position_at.desc()).limit(2000)).all()
        calls = active_call_status(db, [v.id for v in rows])
        vessels = [MapVessel(imo=v.imo, mmsi=v.mmsi, name=v.name, category=v.category, lat=v.lat, lon=v.lon, sog=v.sog,
                             cog=v.cog, heading=v.heading, destination=v.destination, observed_at=v.position_at,
                             stale=is_stale(v.position_at, now), colombo_bound=v.colombo_bound, lk_port=v.lk_port,
                             call_status=calls.get(v.id)) for v in rows]
    return MapResponse(generated_at=now, count=len(vessels), vessels=vessels).model_dump(mode="json")


map_cache = TTLCache(ttl_s=5.0)


@router.get("/map", response_model=MapResponse, summary="Latest positions of commercial vessels (last 6 hours)")
def port_map() -> dict:
    return map_cache.get(build_map_snapshot)


@router.get("/summary", response_model=Summary, summary="Dashboard counters")
def summary(db: Session = Depends(get_db)) -> Summary:
    now = utcnow()
    s = get_settings()
    base = (select(func.count(PortCall.id)).join(Vessel, Vessel.id == PortCall.vessel_id)
            .where(*public_vessel_filter(), *public_call_filter()))

    def count(*conds) -> int:
        return db.scalar(base.where(*conds)) or 0

    latest = db.scalar(select(func.max(Vessel.position_at)).where(*public_vessel_filter()))
    tracked = db.scalar(select(func.count(Vessel.id)).where(*map_vessel_filter(), map_recency_filter(now))) or 0
    return Summary(
        port=PORT_NAME, unlocode=PORT_UNLOCODE, generated_at=now,
        expected_arrivals=count(PortCall.status.in_(("expected", "approaching"))),
        at_anchorage=count(PortCall.status == "anchorage"),
        at_berth=count(PortCall.status == "berthed"),
        departing_next_24h=count(PortCall.status == "berthed", PortCall.departure_predicted <= now + timedelta(hours=24)),
        departed_24h=count(PortCall.status == "departed", PortCall.closed_at >= now - timedelta(hours=24)),
        tracked_vessels=tracked, latest_position_at=latest, feed_mode=s.feed_mode,
        window_note="Counts come from the platform's current port-call records; the map shows "
                    "vessels reported by the live AIS feed in the last 6 hours, worldwide (up to 2,000), plus Colombo-bound ships last seen up to 10 days ago.")


@router.get("/arrivals", response_model=CallsResponse, summary="Inbound vessels (expected and approaching)")
def arrivals(db: Session = Depends(get_db)) -> CallsResponse:
    calls = _load_calls(db, PortCall.status.in_(("expected", "approaching")))
    calls.sort(key=lambda c: _first(c.eta_predicted, c.eta_reported))
    return _respond(calls, utcnow())


@router.get("/anchorage", response_model=CallsResponse, summary="Vessels waiting at the anchorage")
def anchorage(db: Session = Depends(get_db)) -> CallsResponse:
    calls = _load_calls(db, PortCall.status == "anchorage")
    calls.sort(key=lambda c: _first(c.berth_time_predicted, c.anchorage_entry_actual))
    return _respond(calls, utcnow())


@router.get("/berths", response_model=CallsResponse, summary="Vessels alongside (inferred from AIS)")
def berths(db: Session = Depends(get_db)) -> CallsResponse:
    calls = _load_calls(db, PortCall.status == "berthed")
    calls.sort(key=lambda c: _first(c.departure_predicted, c.berth_time_actual))
    return _respond(calls, utcnow())


@router.get("/departures", response_model=CallsResponse, summary="Predicted and recent departures")
def departures(db: Session = Depends(get_db)) -> CallsResponse:
    now = utcnow()
    calls = _load_calls(db, (PortCall.status.in_(("berthed", "departing"))) |
                        ((PortCall.status == "departed") & (PortCall.closed_at >= now - timedelta(hours=24))))
    # Upcoming first (by predicted time), then departing, then departed most recent first.
    def key(c: PortCall):
        if c.status == "departed":
            return (2, -(c.port_exit_actual or c.closed_at or now).timestamp())
        if c.status == "departing":
            return (1, 0.0)
        return (0, _first(c.departure_predicted, FAR_FUTURE).timestamp())
    calls.sort(key=key)
    return _respond(calls, now)


@router.get("/schedule", response_model=CallsResponse, summary="All Colombo calls, filterable")
def schedule(status: str | None = Query(None, pattern="^(expected|approaching|anchorage|berthed|departing|departed)$"),
             category: str | None = Query(None, pattern="^(cargo|tanker|passenger|other)$"),
             include_closed_hours: int = Query(24, ge=0, le=168), limit: int = Query(200, ge=1, le=500),
             db: Session = Depends(get_db)) -> CallsResponse:
    now = utcnow()
    conds = [(PortCall.status.in_(ACTIVE)) | ((PortCall.status == "departed") & (PortCall.closed_at >= now - timedelta(hours=include_closed_hours)))]
    if status:
        conds.append(PortCall.status == status)
    if category:
        conds.append(Vessel.category == category)
    calls = _load_calls(db, *conds, limit=limit)
    calls.sort(key=lambda c: _first(c.arrival_actual, c.eta_predicted, c.eta_reported))
    return _respond(calls, now)


_ACTUAL = {"eta": PortCall.arrival_actual, "berth": PortCall.berth_time_actual, "departure": PortCall.departure_actual}


@router.get("/accuracy", summary="Backtest of stored predictions against inferred actual times")
def accuracy(db: Session = Depends(get_db)) -> dict:
    """Mean absolute error (hours) of each prediction kind, grouped by how far ahead it was made (PRD FR-031)."""
    out: dict[str, list[dict]] = {}
    evaluated: set[int] = set()
    for kind, col in _ACTUAL.items():
        rows = db.execute(select(Prediction.generated_at, Prediction.predicted_for, col, PortCall.id)
                          .join(PortCall, PortCall.id == Prediction.port_call_id)
                          .join(Vessel, Vessel.id == PortCall.vessel_id)
                          .where(Prediction.kind == kind, col.is_not(None), *public_vessel_filter(), *public_call_filter())).all()
        buckets: dict[str, list[float]] = defaultdict(list)
        for gen, pred, actual, cid in rows:
            horizon = (actual - gen).total_seconds() / 3600
            if horizon <= 0:
                continue
            name = "under 6 h ahead" if horizon < 6 else "6-24 h ahead" if horizon < 24 else "over 24 h ahead"
            buckets[name].append((pred - actual).total_seconds() / 3600)
            evaluated.add(cid)
        out[kind] = [{"horizon": h, "samples": len(errs), "mae_hours": round(mean(abs(e) for e in errs), 2),
                      "bias_hours": round(mean(errs), 2)}
                     for h, errs in sorted(buckets.items())]
    return {"calls_evaluated": len(evaluated), "kinds": out,
            "note": "Bias > 0 means predictions were later than the inferred actual time. Actual times are themselves "
                    "inferred from AIS and approximate geofences, so this measures consistency, not official accuracy."}


@router.get("/geofences", summary="Approximate geofences used for inferred events")
def geofences() -> dict:
    return {"reference_point": {"lat": PORT_REF[0], "lon": PORT_REF[1]}, "approach_radius_nm": APPROACH_RADIUS_NM,
            "zones": jsonable_encoder([{**g, "polygon": [list(p) for p in g["polygon"]]} for g in GEOFENCES]),
            "warning": "Approximate hand-drawn zones, not surveyed port limits. Do not use for navigation."}
