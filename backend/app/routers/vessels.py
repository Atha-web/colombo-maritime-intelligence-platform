"""Vessel discovery, profile and track endpoints (PRD 5.1 - 5.3)."""
from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.classify import normalize_name
from app.db import get_db
from app.deps import active_call_status, current_call, identifier_kind, map_vessel_filter, resolve_vessel
from app.services.eta_service import eta_for_vessel
from app.models import Position, ScheduledCall, Vessel
from app.routers.insights import _scheduled_out
from app.schemas import (LABEL_AIS, LABEL_ESTIMATE, LABEL_INFERRED, LABEL_OFFICIAL, SearchResponse,
                         VesselDetail)
from app.services.ingest import utcnow
from app.services.presenters import berth_overdue, port_call_out, vessel_summary

def fmt_age(delta) -> str:
    mins = int(delta.total_seconds() // 60)
    return f"{mins} min" if mins < 90 else f"{mins // 60} h" if mins < 48 * 60 else f"{mins // 1440} days"


router = APIRouter(prefix="/api/v1", tags=["vessels"])

IDENT = Path(min_length=2, max_length=40, description="IMO (7 digits), MMSI (9 digits) or exact vessel name")


@router.get("/search", response_model=SearchResponse, summary="Search vessels by name, IMO or MMSI")
def search(q: str = Query(min_length=2, max_length=40, description="Vessel name (partial), IMO or MMSI"),
           limit: int = Query(20, ge=1, le=50), db: Session = Depends(get_db)) -> SearchResponse:
    q = q.strip()
    kind = identifier_kind(q)
    stmt = select(Vessel).where(*map_vessel_filter())  # same visibility as the map
    note = None
    scheduled: list[ScheduledCall] = []
    if kind == "imo":
        stmt = stmt.where(Vessel.imo == q)
    elif kind == "mmsi":
        stmt = stmt.where(Vessel.mmsi == q)
    else:
        norm = normalize_name(q)
        rank = case((Vessel.name_norm == norm, 0), (Vessel.name_norm.startswith(norm, autoescape=True), 1), else_=2)
        # Every word must appear somewhere in the name, so "sim star" finds "SIM GOLDEN STAR 4".
        for token in norm.split()[:6]:
            stmt = stmt.where(Vessel.name_norm.contains(token, autoescape=True))
        stmt = stmt.order_by(rank)
        waiting = select(ScheduledCall)
        for token in norm.split()[:6]:
            waiting = waiting.where(ScheduledCall.name_norm.contains(token, autoescape=True))
        scheduled = list(db.scalars(waiting.order_by(ScheduledCall.name_norm).limit(limit)))
    rows = db.scalars(stmt.order_by(Vessel.position_at.desc().nulls_last()).limit(limit)).all()
    now = utcnow()
    calls = active_call_status(db, [v.id for v in rows])
    if not rows and not scheduled:
        known = db.scalar(select(func.count(Vessel.id)).where(*map_vessel_filter())) or 0
        latest = db.scalar(select(func.max(Vessel.position_at)).where(*map_vessel_filter()))
        seen = (f"This platform has seen {known} vessel{'' if known == 1 else 's'} so far"
                + (f", the latest position {fmt_age(now - latest)} ago" if latest else "") + ". ")
        hint = ("Try the vessel's IMO or MMSI number, or a shorter part of the name. "
                if kind == "name" else "Check the number for typos. ")
        note = ("No vessel matched. " + seen + hint + "Searches cover vessels reported by the live AIS feed, plus ships "
                "on an imported berthing schedule by name only. Searching the whole world needs a licensed vessel catalogue.")
    return SearchResponse(query=q, kind=kind, note=note, count=len(rows),
                          results=[vessel_summary(v, now, calls.get(v.id)) for v in rows],
                          scheduled=[_scheduled_out(s) for s in scheduled])


@router.get("/vessels/{identifier}", response_model=VesselDetail, summary="Vessel profile, position, Colombo call and ETA")
def vessel_detail(identifier: str = IDENT, db: Session = Depends(get_db)) -> VesselDetail:
    v = resolve_vessel(db, identifier)
    now = utcnow()
    call = current_call(db, v.id)
    summary = vessel_summary(v, now, call.status if call and call.status not in ("departed", "cancelled") else None)

    eta = None
    pre_arrival = call is None or call.status in ("expected", "approaching") and call.arrival_actual is None
    if v.lat is not None and v.position_at is not None and pre_arrival:
        if not v.colombo_bound and call is None:
            eta = {"available": False, "label": LABEL_ESTIMATE,
                   "reason": "No Colombo destination or port call is on record for this vessel, so no Colombo ETA is inferred."}
        else:
            result = eta_for_vessel(db, v, now)
            eta = result.to_dict()
            berthing = call.berth_time_predicted if call and call.berth_time_scheduled else None
            overdue = call is not None and berth_overdue(call, now)
            if result.available and result.stale and (overdue or berthing and result.eta > berthing):  # same rule as the lifecycle
                eta = {"available": False, "label": LABEL_ESTIMATE,
                       "reason": "The last position is old and its estimate conflicts with the scheduled berthing."}

    return VesselDetail(
        **summary.model_dump(), callsign=v.callsign, ship_type=v.ship_type, length_m=v.length_m, beam_m=v.beam_m,
        draught_m=v.draught_m, reported_eta=v.reported_eta, colombo_bound_basis=v.colombo_bound_basis,
        first_seen_at=v.created_at, port_call=port_call_out(call, now, detail=True) if call else None, eta=eta,
        labels={"position": LABEL_AIS, "reported_eta": LABEL_AIS,
                "estimate": LABEL_ESTIMATE, "inferred": LABEL_INFERRED, "official": LABEL_OFFICIAL})


@router.get("/vessels/{identifier}/track", summary="Stored position history for the map track")
def vessel_track(identifier: str = IDENT, hours: int = Query(48, ge=1, le=720),
                 limit: int = Query(600, ge=2, le=2000), db: Session = Depends(get_db)) -> dict:
    v = resolve_vessel(db, identifier)
    now = utcnow()
    rows = db.execute(select(Position.lat, Position.lon, Position.sog, Position.cog, Position.observed_at)
                      .where(Position.vessel_id == v.id, Position.observed_at >= now - timedelta(hours=hours))
                      .order_by(Position.observed_at.desc()).limit(limit)).all()
    points = [{"lat": r.lat, "lon": r.lon, "sog": r.sog, "cog": r.cog, "observed_at": r.observed_at} for r in reversed(rows)]
    return {"mmsi": v.mmsi, "imo": v.imo, "name": v.name, "hours": hours, "count": len(points), "points": points,
            "label": LABEL_AIS,
            "note": "History is stored at most once per minute per vessel and only for the periods the feed was connected."}
