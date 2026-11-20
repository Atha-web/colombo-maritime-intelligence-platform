"""Shared query helpers: what the public is allowed to see, vessel resolution and a snapshot cache."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session, joinedload

from app.classify import is_valid_imo, is_valid_mmsi, normalize_name
from app.models import PortCall, Vessel
from app.services.ingest import utcnow
from app.services.lifecycle import ACTIVE

MAP_MAX_AGE = timedelta(hours=6)
# Free AIS feeds have no coverage over much of the Indian Ocean, so a Colombo-bound ship can go quiet for days mid-voyage.
# Such ships stay on the map (faded, at their last known position) for this long.
GAP_MAX_AGE = timedelta(days=10)


def public_vessel_filter() -> list:
    """Only classified commercial vessels are public (FR-006)."""
    conds: list = [Vessel.is_commercial.is_(True)]
    return conds


def map_vessel_filter() -> list:
    """Map/profile visibility: commercial vessels plus ships whose static message hasn't arrived yet.

    Static data (ship type) arrives only every few minutes per ship, so requiring classification hides
    every new contact. Ships already classified as non-commercial stay hidden.
    """
    return [or_(Vessel.is_commercial.is_(True), Vessel.ship_type.is_(None))]


def map_recency_filter(now: datetime):
    """Recent ships, plus Colombo-bound ships last seen up to GAP_MAX_AGE ago."""
    return or_(Vessel.position_at >= now - MAP_MAX_AGE,
               and_(or_(Vessel.colombo_bound.is_(True), Vessel.lk_port.is_not(None)), Vessel.position_at >= now - GAP_MAX_AGE))


def public_call_filter() -> list:
    return []


def identifier_kind(q: str) -> str:
    q = q.strip()
    if q.isdigit() and len(q) == 7:
        return "imo"
    if q.isdigit() and len(q) == 9:
        return "mmsi"
    return "name"


def resolve_vessel(db: Session, identifier: str) -> Vessel:
    ident = identifier.strip()
    kind = identifier_kind(ident)
    stmt = select(Vessel).where(*map_vessel_filter())  # so a map marker's profile link resolves
    if kind == "imo":
        stmt = stmt.where(Vessel.imo == ident)
    elif kind == "mmsi":
        stmt = stmt.where(Vessel.mmsi == ident)
    else:
        stmt = stmt.where(Vessel.name_norm == normalize_name(ident))
    vessel = db.scalars(stmt.order_by(Vessel.position_at.desc().nulls_last()).limit(1)).first()
    if vessel is None:
        hint = ""
        if kind == "imo" and not is_valid_imo(ident):
            hint = " (that is not a valid IMO number)"
        elif kind == "mmsi" and not is_valid_mmsi(ident):
            hint = " (that is not a valid MMSI)"
        raise HTTPException(status_code=404, detail=f"Vessel not found in the available data sources{hint}")
    return vessel


def current_call(db: Session, vessel_id: int) -> PortCall | None:
    """The open call, else the most recent closed one (so a departed vessel still shows its visit)."""
    base = select(PortCall).options(joinedload(PortCall.events), joinedload(PortCall.vessel)).where(PortCall.vessel_id == vessel_id)
    call = db.scalars(base.where(PortCall.status.in_(ACTIVE)).order_by(PortCall.opened_at.desc()).limit(1)).unique().first()
    if call is None:
        call = db.scalars(base.where(PortCall.status == "departed").order_by(PortCall.closed_at.desc()).limit(1)).unique().first()
    return call


def active_call_status(db: Session, vessel_ids: list[int]) -> dict[int, str]:
    if not vessel_ids:
        return {}
    rows = db.execute(select(PortCall.vessel_id, PortCall.status).where(
        PortCall.vessel_id.in_(vessel_ids), PortCall.status.in_(ACTIVE))).all()
    return {vid: st for vid, st in rows}


class TTLCache:
    """Tiny thread-safe time-based cache. Shields the database from bursts of identical public requests."""

    def __init__(self, ttl_s: float) -> None:
        self.ttl, self._lock, self._value, self._at = ttl_s, threading.Lock(), None, 0.0

    def get(self, builder) -> Any:
        with self._lock:
            now = time.monotonic()
            if self._value is None or now - self._at >= self.ttl:
                self._value, self._at = builder(), now
            return self._value


def now() -> datetime:
    return utcnow()
