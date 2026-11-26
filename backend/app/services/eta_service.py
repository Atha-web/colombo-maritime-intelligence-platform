"""One place that produces a vessel's arrival ETA: physical baseline, refined by the learned model if deployed."""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.eta import EtaResult, predict_eta
from app.ml.serve import apply_model
from app.models import Position, Vessel


def eta_for_vessel(db: Session, v: Vessel, now: datetime) -> EtaResult:
    sogs = [s for (s,) in db.execute(select(Position.sog).where(
        Position.vessel_id == v.id, Position.observed_at >= now - timedelta(hours=3))
        .order_by(Position.observed_at.desc()).limit(40)).all()]
    base = predict_eta(v.lat, v.lon, v.sog, v.position_at, sogs, now, get_settings().stale_after_minutes,
                       reported_eta=v.reported_eta)
    return apply_model(base, v, sogs)
