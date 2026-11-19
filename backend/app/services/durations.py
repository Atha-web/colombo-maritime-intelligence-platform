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


def _observed(db: Session, category: str, start_col, end_col, simulated: bool) -> list[float]:
    rows = db.execute(
        select(start_col, end_col)
        .join(Vessel, Vessel.id == PortCall.vessel_id)
        .where(Vessel.category == category, PortCall.is_simulated == simulated,
               start_col.is_not(None), end_col.is_not(None))
    ).all()
    return [(e - s).total_seconds() / 3600 for s, e in rows if e > s]


def expected_wait(db: Session, category: str, simulated: bool) -> Duration:
    obs = _observed(db, category, PortCall.arrival_actual, PortCall.berth_time_actual, simulated)
    if len(obs) >= MIN_SAMPLES:
        return Duration(median(obs), SPREAD, f"median of {len(obs)} observed Colombo calls", True)
    return Duration(PRIORS.get(category, PRIORS["unknown"])[0], SPREAD, "generic prior (not measured at Colombo)", False)


def expected_stay(db: Session, category: str, simulated: bool) -> Duration:
    obs = _observed(db, category, PortCall.berth_time_actual, PortCall.departure_actual, simulated)
    if len(obs) >= MIN_SAMPLES:
        return Duration(median(obs), SPREAD, f"median of {len(obs)} observed Colombo calls", True)
    return Duration(PRIORS.get(category, PRIORS["unknown"])[1], SPREAD, "generic prior (not measured at Colombo)", False)
