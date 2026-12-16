"""Experimental ML arrival estimate. The model learns how far the distance-and-speed formula is usually off:
it predicts log(actual hours / formula hours), so it starts from the formula and corrects it.

It answers only for situations like its training data. Everything else gets a note saying why there is no number.
The model file is a joblib pickle: load only a file this project's trainer wrote.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
from math import exp, isnan, nan
from pathlib import Path
from statistics import mean, pstdev

from app.config import get_settings
from app.eta import MIN_USABLE_SPEED_KN, formula_hours, underway_speed
from app.geo import PORT_REF, bearing_deg, route_distance_nm, waypoints_to_port
from app.models import Vessel

log = logging.getLogger(__name__)
FEATURES = ("distance_nm", "sog_kn", "smoothed_speed_kn", "speed_variation", "course_off_deg", "is_tanker", "length_m")


@dataclass(frozen=True)
class MlResult:
    eta: datetime | None = None
    lower: datetime | None = None
    upper: datetime | None = None
    note: str | None = None


def features(dist_nm: float, sog: float, speed: float, usable: list[float], course_off: float, tanker: bool,
             length_m: float | None) -> list[float]:
    variation = pstdev(usable) / mean(usable) if len(usable) >= 4 else nan
    return [dist_nm, sog, speed, variation, course_off, float(tanker), length_m if length_m else nan]


def course_off(cog: float | None, bearing: float) -> float:
    """Degrees (0-180) between where the ship is heading and where it has to go."""
    if cog is None or isnan(cog) or not 0 <= cog < 360:
        return nan
    return abs((cog - bearing + 180) % 360 - 180)


@lru_cache(maxsize=1)
def _read(path: str, _mtime: float) -> dict:
    import joblib  # imported lazily: only needed when a model file exists

    return joblib.load(path)


def load_model() -> dict | None:
    path = Path(get_settings().ml_model_path)
    if not path.is_file():
        return None
    try:
        return _read(str(path), path.stat().st_mtime)
    except Exception:  # noqa: BLE001 - a broken model must never stop the port-call cycle
        log.exception("Could not load the ML arrival model")
        return None


def predict(v: Vessel, recent_sogs: list[float], now: datetime) -> MlResult:
    model = load_model()
    if model is None:
        return MlResult(note="No ML model installed")
    if v.category not in ("cargo", "tanker"):
        return MlResult(note="Model only covers cargo ships and tankers")
    if v.lat is None or v.lon is None or v.position_at is None:
        return MlResult(note="No position")
    stale = get_settings().stale_after_minutes
    if (now - v.position_at).total_seconds() > stale * 60:
        return MlResult(note=f"Position is more than {stale} min old")
    speed, usable = underway_speed(v.sog, recent_sogs)
    if speed is None or v.sog is None or v.sog < MIN_USABLE_SPEED_KN:
        return MlResult(note="Ship is not under way")
    dist = route_distance_nm(v.lat, v.lon)
    low, high = model["meta"]["distance_range_nm"]
    if not low <= dist <= high:
        return MlResult(note=f"Distance is outside the model's range ({low:.0f}–{high:.0f} nm)")
    target = (waypoints_to_port(v.lat, v.lon) or [PORT_REF])[0]
    x = [features(dist, v.sog, speed, usable, course_off(v.cog, bearing_deg(v.lat, v.lon, *target)),
                  v.category == "tanker", v.length_m)]
    base = formula_hours(dist, speed)
    try:
        mid, lo, hi = (base * exp(float(model[k].predict(x)[0])) for k in ("mid", "low", "high"))
    except Exception:  # noqa: BLE001
        log.exception("ML arrival prediction failed")
        return MlResult(note="ML prediction failed")
    lo, hi = min(lo, mid), max(hi, mid)  # separately fitted quantiles can cross
    eta, lower, upper = (max(now, v.position_at + timedelta(hours=h)) for h in (mid, lo, hi))
    return MlResult(eta=eta, lower=lower, upper=upper)
