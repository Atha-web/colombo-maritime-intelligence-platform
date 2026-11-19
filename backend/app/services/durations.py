"""Expected anchorage waits and berth stays for the berth/departure predictions.

Without authorised terminal data there is no ground truth for these durations. We therefore start
from *generic priors* (hours, by vessel category) that are NOT measured at Colombo, and switch to
the observed median of completed Colombo calls automatically once enough have been recorded.
"""
from __future__ import annotations

from dataclasses import dataclass
from statistics import median

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import PortCall, Vessel

MIN_SAMPLES = 5
# (anchorage wait hours, berth stay hours, +/- spread as a fraction)
PRIORS: dict[str, tuple[float, float]] = {
    "cargo": (8.0, 24.0),
    "tanker": (12.0, 30.0),
    "passenger": (1.0, 10.0),
    "other": (8.0, 24.0),
    "unknown": (8.0, 24.0),
}
SPREAD = 0.5            # +/-50% band around the central estimate
PILOTAGE_HOURS = 1.5    # anchorage/approach -> alongside transit when no queue applies


@dataclass(frozen=True)
class Duration:
    hours: float
    spread: float
    basis: str  # human-readable provenance, shown to users
    observed: bool


def _observed(db: Session, category: str, start_col, end_col) -> list[float]:
    rows = db.execute(
        select(start_col, end_col)
        .join(Vessel, Vessel.id == PortCall.vessel_id)
        .where(Vessel.category == category,
               start_col.is_not(None), end_col.is_not(None))
    ).all()
    return [(e - s).total_seconds() / 3600 for s, e in rows if e > s]


def observed_schedule_delay(db: Session, category: str, cache: dict | None = None) -> tuple[float, int] | None:
    """Median hours by which actual berthing ran after the SLPA scheduled time, with the sample size (None if too few)."""
    if cache is not None and ("delay", category) in cache:
        return cache[("delay", category)]
    # Unlike _observed, early berthings (negative gaps) count: they pull the median forward.
    rows = db.execute(select(PortCall.berth_time_scheduled, PortCall.berth_time_actual).join(Vessel, Vessel.id == PortCall.vessel_id)
                      .where(Vessel.category == category, PortCall.berth_time_scheduled.is_not(None),
                             PortCall.berth_time_actual.is_not(None))).all()
    obs = [(a - s).total_seconds() / 3600 for s, a in rows]
    out = (median(obs), len(obs)) if len(obs) >= MIN_SAMPLES else None
    if cache is not None:
        cache[("delay", category)] = out
    return out


def expected_wait(db: Session, category: str, cache: dict | None = None) -> Duration:
    """`cache` (optional) memoises per category so one lifecycle cycle scans port_calls once, not once per vessel."""
    if cache is not None and ("wait", category) in cache:
        return cache[("wait", category)]
    obs = _observed(db, category, PortCall.arrival_actual, PortCall.berth_time_actual)
    if len(obs) >= MIN_SAMPLES:
        d = Duration(median(obs), SPREAD, f"median of {len(obs)} observed Colombo calls", True)
    else:
        d = Duration(PRIORS.get(category, PRIORS["unknown"])[0], SPREAD, "generic prior (not measured at Colombo)", False)
    if cache is not None:
        cache[("wait", category)] = d
    return d


def expected_stay(db: Session, category: str, cache: dict | None = None) -> Duration:
    if cache is not None and ("stay", category) in cache:
        return cache[("stay", category)]
    obs = _observed(db, category, PortCall.berth_time_actual, PortCall.departure_actual)
    if len(obs) >= MIN_SAMPLES:
        d = Duration(median(obs), SPREAD, f"median of {len(obs)} observed Colombo calls", True)
    else:
        d = Duration(PRIORS.get(category, PRIORS["unknown"])[1], SPREAD, "generic prior (not measured at Colombo)", False)
    if cache is not None:
        cache[("stay", category)] = d
    return d
