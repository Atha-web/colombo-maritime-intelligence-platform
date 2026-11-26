"""Transparent ETA model: route-aware distance divided by a smoothed speed, with an uncertainty band.

This is a physical screening model, not machine learning and not an official ETA. It never sees
weather, port congestion, pilotage or the master's intentions; the API labels it PLATFORM ESTIMATE.
A learned model is only appropriate once verified arrival events have been collected (PRD FR-027).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from statistics import mean, median, pstdev

from app.geo import route_distance_nm

METHOD = "route-aware-distance-speed-v1"
REPORTED_METHOD = "crew-eta-speed-check-v1"
MAX_PLAUSIBLE_SPEED_KN = 20.0  # shortcut: one limit for all ship types and an uncalibrated range; revisit with arrival history
MIN_USABLE_SPEED_KN = 3.0
MAX_POSITION_AGE_H = 12.0
GAP_MIN_DIST_NM = 300.0    # beyond this, a silent ship is assumed to be out of AIS coverage, not lost
GAP_MAX_AGE_H = 240.0     # ...for up to ten days
APPROACH_SLOW_NM = 12.0   # last miles are steamed slower (pilotage / traffic)
APPROACH_SPEED_KN = 10.0


@dataclass
class EtaResult:
    available: bool
    reason: str | None = None
    method: str = METHOD
    generated_at: datetime | None = None
    position_at: datetime | None = None
    stale: bool = False
    distance_nm: float | None = None
    speed_kn_used: float | None = None
    speed_samples: int = 0
    eta: datetime | None = None
    lower: datetime | None = None
    upper: datetime | None = None
    confidence: str | None = None

    def to_dict(self) -> dict:
        d = asdict(self)
        for k in ("generated_at", "position_at", "eta", "lower", "upper"):
            d[k] = d[k].isoformat() if d[k] else None
        d["label"] = "PLATFORM ESTIMATE"
        d["disclaimer"] = (
            "Indicative estimate from distance and speed only. It ignores weather, traffic, anchorage "
            "queues, pilotage and port instructions, and is not an official ETA or a navigation aid."
        )
        return d


def earliest_arrival(lat: float, lon: float, position_at: datetime) -> datetime:
    """No ship can be at Colombo before this, however old the position is."""
    return position_at + timedelta(hours=route_distance_nm(lat, lon) / MAX_PLAUSIBLE_SPEED_KN)


def underway_speed(sog: float | None, recent_sogs: list[float]) -> tuple[float | None, list[float]]:
    """Smoothed speed (None when the ship has no usable speed) and the usable recent samples."""
    usable = [s for s in recent_sogs if s is not None and s >= MIN_USABLE_SPEED_KN]
    current = sog if sog is not None and sog >= MIN_USABLE_SPEED_KN else None
    if current is None and not usable:
        return None, usable
    return (mean([current, median(usable)]) if current is not None and usable else (current or median(usable))), usable


def formula_hours(dist_nm: float, speed_kn: float) -> float:
    hours = dist_nm / speed_kn
    if dist_nm > APPROACH_SLOW_NM and speed_kn > APPROACH_SPEED_KN:
        hours += APPROACH_SLOW_NM * (1 / APPROACH_SPEED_KN - 1 / speed_kn)
    return hours


def predict_eta(lat: float, lon: float, sog: float | None, position_at: datetime, recent_sogs: list[float],
                now: datetime, stale_after_minutes: int = 60, reported_eta: datetime | None = None) -> EtaResult:
    age_h = (now - position_at).total_seconds() / 3600
    base = EtaResult(available=False, generated_at=now, position_at=position_at,
                     stale=age_h * 60 > stale_after_minutes)
    far = route_distance_nm(lat, lon) >= GAP_MIN_DIST_NM
    if age_h > (GAP_MAX_AGE_H if far else MAX_POSITION_AGE_H):
        base.reason = "The latest position is too old to estimate an arrival time."
        return base

    speed, usable = underway_speed(sog, recent_sogs)
    if speed is None:
        # No speed to extrapolate (anchored or moored): use the crew's ETA, but only if the ship can still make it.
        if reported_eta is not None and reported_eta > now:
            dist = route_distance_nm(lat, lon)
            earliest = max(now, earliest_arrival(lat, lon, position_at))
            if reported_eta >= earliest:
                margin = max(timedelta(hours=12), (reported_eta - now) * 0.25)
                base.available, base.method, base.confidence = True, REPORTED_METHOD, "low"
                base.distance_nm, base.eta = round(dist, 1), reported_eta
                base.lower, base.upper = max(earliest, reported_eta - margin), reported_eta + 2 * margin
                return base
        base.reason = "The vessel is not under way at a usable speed."
        return base
    base.speed_kn_used = round(speed, 1)
    base.speed_samples = len(usable)

    dist = route_distance_nm(lat, lon)
    base.distance_nm = round(dist, 1)
    hours = formula_hours(dist, speed)

    cv = pstdev(usable) / mean(usable) if len(usable) >= 4 and mean(usable) > 0 else 0.10
    band = max(0.05, min(0.35, 0.05 + 1.5 * cv + dist / 20000))
    est = position_at + timedelta(hours=hours)
    lo = position_at + timedelta(hours=hours * (1 - band))
    hi = position_at + timedelta(hours=hours * (1 + band) + 0.5)
    if position_at + timedelta(hours=hours * (1 + band) + 48) < now:
        base.reason = "The vessel should have arrived by now but no recent position has been received."
        return base
    # An ETA in the past while the vessel is still not in port means the data is behind; show "now".
    est, lo, hi = (max(x, now) for x in (est, lo, hi))

    if len(usable) >= 8 and cv < 0.04 and dist <= 300:
        confidence = "high"
    elif dist > 1500 or len(usable) < 3:
        confidence = "low"
    else:
        confidence = "medium"
    if age_h > MAX_POSITION_AGE_H:
        confidence = "low"  # extrapolated across a coverage gap from the last known position
    base.available, base.eta, base.lower, base.upper, base.confidence = True, est, lo, hi, confidence
    return base
