"""Monthly API-call counter for metered providers, stored on the source's DataSource row."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import Session

from app.models import DataSource


def _period(now: datetime) -> str:
    return now.strftime("%Y-%m")


def used(db: Session, source: str, now: datetime) -> int:
    row = db.get(DataSource, source)
    return (row.quota_used or 0) if row and row.quota_period == _period(now) else 0


def spend(db: Session, source: str, kind: str, n: int, now: datetime) -> None:
    row = db.get(DataSource, source)
    if row is None:
        row = DataSource(name=source, kind=kind, status="connecting", records_received=0, records_rejected=0)
        db.add(row)
    if row.quota_period != _period(now):
        row.quota_period, row.quota_used = _period(now), 0
    row.quota_used = (row.quota_used or 0) + n
    row.last_poll_at = now
    db.flush()
