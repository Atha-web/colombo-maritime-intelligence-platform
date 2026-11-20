"""Normalised ingestion contract shared by every provider (AISstream, schedule import).

Providers translate their payloads into PositionUpdate / StaticUpdate. This module validates them
(PRD NFR-009), de-duplicates, throttles history writes and stores everything with provenance.
"""
from __future__ import annotations

import json
import logging
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.classify import classify_ship_type, is_valid_mmsi, normalize_name, parse_colombo_destination, parse_srilanka_destination
from app.config import get_settings
from app.models import DataSource, Position, Vessel

log = logging.getLogger(__name__)
MAX_FUTURE = timedelta(minutes=5)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class PositionUpdate:
    mmsi: str
    lat: float
    lon: float
    observed_at: datetime
    source: str
    sog: float | None = None
    cog: float | None = None
    heading: int | None = None
    nav_status: int | None = None
    name: str | None = None


@dataclass
class StaticUpdate:
    mmsi: str
    source: str
    name: str | None = None
    imo: str | None = None
    callsign: str | None = None
    ship_type: int | None = None
    length_m: float | None = None
    beam_m: float | None = None
    draught_m: float | None = None
    destination: str | None = None
    eta: datetime | None = None


def _position_problem(u: PositionUpdate, now: datetime) -> str | None:
    """Why a position is unusable (None = fine). Reasons are shown on the status page."""
    if not is_valid_mmsi(u.mmsi):
        return "invalid_mmsi"
    if not (-90 <= u.lat <= 90 and -180 <= u.lon <= 180) or (u.lat == 0 and u.lon == 0):
        return "invalid_coordinates"
    if u.observed_at.tzinfo is None or u.observed_at > now + MAX_FUTURE:
        return "bad_timestamp"
    return None


def _valid_position(u: PositionUpdate, now: datetime) -> bool:
    return _position_problem(u, now) is None


def _why(reasons: Counter | None, reason: str) -> None:
    if reasons is not None:
        reasons[reason] += 1


def _clean(u: PositionUpdate) -> PositionUpdate:
    u.sog = u.sog if u.sog is not None and 0 <= u.sog < 102.3 else None  # 102.3 = "not available"
    u.cog = u.cog if u.cog is not None and 0 <= u.cog < 360 else None     # 360 = "not available"
    u.heading = u.heading if u.heading is not None and 0 <= u.heading <= 359 else None  # 511 = n/a
    return u


class Ingestor:
    """Stateful because history writes are throttled per vessel."""

    def __init__(self) -> None:
        self._settings = get_settings()
        self._last_history: dict[int, datetime] = {}

    # ------------------------------------------------------------------ vessels
    def _get_or_create(self, db: Session, mmsi: str, now: datetime, cache: dict[str, Vessel] | None = None) -> Vessel:
        vessel = cache.get(mmsi) if cache is not None else db.scalar(select(Vessel).where(Vessel.mmsi == mmsi))
        if vessel is None:
            vessel = Vessel(mmsi=mmsi, name="UNKNOWN", name_norm="UNKNOWN", category="unknown",
                            is_commercial=False, created_at=now, updated_at=now)
            db.add(vessel)
            db.flush()
            if cache is not None:
                cache[mmsi] = vessel
        return vessel

    def _keep_history(self, vessel: Vessel, u: PositionUpdate) -> bool:
        """Trails are stored for Colombo-bound ships and ships inside the history area only (keeps a global feed small)."""
        if vessel.colombo_bound:
            return True
        lat0, lon0, lat1, lon1 = self._settings.history_box
        return lat0 <= u.lat <= lat1 and lon0 <= u.lon <= lon1

    def apply_positions(self, db: Session, updates: list[PositionUpdate], now: datetime | None = None,
                        reasons: Counter | None = None) -> tuple[int, int]:
        now = now or utcnow()
        # Within one batch only the newest report per vessel matters for "latest" state.
        latest: dict[str, PositionUpdate] = {}
        history: dict[str, list[PositionUpdate]] = {}
        accepted = rejected = 0
        for u in updates:
            problem = _position_problem(u, now)
            if problem:
                rejected += 1
                _why(reasons, problem)
                continue
            u = _clean(u)
            history.setdefault(u.mmsi, []).append(u)
            if u.mmsi not in latest or u.observed_at > latest[u.mmsi].observed_at:
                latest[u.mmsi] = u

        known = {v.mmsi: v for v in db.scalars(select(Vessel).where(Vessel.mmsi.in_(list(latest))))} if latest else {}
        for mmsi, newest in latest.items():
            vessel = self._get_or_create(db, mmsi, now, known)
            if vessel.position_at is not None and newest.observed_at <= vessel.position_at:
                rejected += 1  # duplicate or out-of-order
                _why(reasons, "duplicate_or_old")
                continue
            accepted += 1
            vessel.lat, vessel.lon = newest.lat, newest.lon
            vessel.sog, vessel.cog, vessel.heading, vessel.nav_status = newest.sog, newest.cog, newest.heading, newest.nav_status
            vessel.position_at, vessel.position_received_at, vessel.position_source = newest.observed_at, now, newest.source
            vessel.updated_at = now
            if newest.name and normalize_name(newest.name) not in ("", "UNKNOWN") and vessel.name in ("UNKNOWN", ""):
                vessel.name = normalize_name(newest.name)
                vessel.name_norm = vessel.name

            if not self._keep_history(vessel, newest):
                continue
            last = self._last_history.get(vessel.id)
            interval = timedelta(seconds=self._settings.position_min_interval_s)
            for u in sorted(history[mmsi], key=lambda x: x.observed_at):
                if last is None or u.observed_at - last >= interval:
                    db.add(Position(vessel_id=vessel.id, lat=u.lat, lon=u.lon, sog=u.sog, cog=u.cog,
                                    heading=u.heading, nav_status=u.nav_status, observed_at=u.observed_at,
                                    received_at=now, source=u.source))
                    last = u.observed_at
            if last is not None:
                self._last_history[vessel.id] = last
        return accepted, rejected

    def apply_static(self, db: Session, updates: list[StaticUpdate], now: datetime | None = None,
                     reasons: Counter | None = None) -> tuple[int, int]:
        now = now or utcnow()
        accepted = rejected = 0
        known = {v.mmsi: v for v in db.scalars(select(Vessel).where(Vessel.mmsi.in_([u.mmsi for u in updates])))} if updates else {}
        for u in updates:
            if not is_valid_mmsi(u.mmsi):
                rejected += 1
                _why(reasons, "invalid_mmsi")
                continue
            vessel = self._get_or_create(db, u.mmsi, now, known)
            name = normalize_name(u.name)
            if name and name != "UNKNOWN":
                vessel.name, vessel.name_norm = name, name
            if u.imo and u.imo.isdigit() and len(u.imo) == 7 and u.imo != "0000000":
                vessel.imo = u.imo
            if u.callsign:
                vessel.callsign = normalize_name(u.callsign)[:16] or vessel.callsign
            if u.ship_type is not None:
                vessel.ship_type = u.ship_type
                vessel.category, vessel.is_commercial = classify_ship_type(u.ship_type)
            vessel.length_m = u.length_m or vessel.length_m
            vessel.beam_m = u.beam_m or vessel.beam_m
            vessel.draught_m = u.draught_m or vessel.draught_m
            if u.destination is not None:
                vessel.destination = normalize_name(u.destination)[:64] or None
                bound, basis = parse_colombo_destination(vessel.destination)
                vessel.lk_port = parse_srilanka_destination(vessel.destination)
                # A schedule-derived binding is stronger evidence than AIS text; keep it.
                if not (vessel.colombo_bound and (vessel.colombo_bound_basis or "").startswith("Port schedule")):
                    vessel.colombo_bound, vessel.colombo_bound_basis = bound, basis
            if u.eta is not None:
                vessel.reported_eta = u.eta
            vessel.updated_at = now
            accepted += 1
        return accepted, rejected


# ------------------------------------------------------------------ data-source health
def record_source(db: Session, name: str, kind: str, *, ok: int = 0, rejected: int = 0,
                  error: str | None = None, status: str | None = None, now: datetime | None = None,
                  reasons: dict[str, int] | None = None) -> None:
    now = now or utcnow()
    src = db.get(DataSource, name)
    if src is None:
        src = DataSource(name=name, kind=kind, status="not_configured", records_received=0, records_rejected=0)
        db.add(src)
    src.records_received = (src.records_received or 0) + ok
    src.records_rejected = (src.records_rejected or 0) + rejected
    if reasons:
        merged = json.loads(src.reject_reasons or "{}")
        for k, v in reasons.items():
            merged[k] = merged.get(k, 0) + v
        src.reject_reasons = json.dumps(merged)
    if ok:
        src.last_success_at = src.last_record_at = now
        src.status = status or "connected"
    if error:
        src.last_error, src.last_error_at = error[:500], now
        src.status = status or "degraded"
    elif status:
        src.status = status
    src.updated_at = now
