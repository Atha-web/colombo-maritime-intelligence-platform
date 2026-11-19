"""Shared query helpers: what the public is allowed to see, vessel resolution and a snapshot cache."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.classify import is_valid_imo, is_valid_mmsi, normalize_name
from app.config import get_settings
from app.models import PortCall, Vessel
from app.services.ingest import utcnow
from app.services.lifecycle import ACTIVE

MAP_MAX_AGE = timedelta(hours=6)


def public_vessel_filter() -> list:
    """Only classified commercial vessels are public (FR-006); simulated rows only in simulator mode (FR-040)."""
    conds: list = [Vessel.is_commercial.is_(True)]
    if not get_settings().show_simulated:
        conds.append(Vessel.is_simulated.is_(False))
    return conds


def public_call_filter() -> list:
    return [] if get_settings().show_simulated else [PortCall.is_simulated.is_(False)]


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
    stmt = select(Vessel).where(*public_vessel_filter())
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
