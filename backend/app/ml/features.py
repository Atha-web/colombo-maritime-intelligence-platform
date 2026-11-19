"""Feature engineering for the learned ETA model, shared by training and serving so they cannot drift apart."""
from __future__ import annotations

from datetime import datetime
from statistics import median, pstdev

from app import eta as baseline
from app.geo import PORT_REF, bearing_deg, route_distance_nm

FEATURES = [
    "route_nm", "sog", "median_sog", "speed_std", "course_off", "log_baseline_h",
    "is_cargo", "is_tanker", "is_passenger", "length_m", "draught_m",
]


def feature_row(lat: float, lon: float, sog: float | None, cog: float | None, recent_sogs: list[float],
                category: str, length_m: float | None, draught_m: float | None,
                position_at: datetime) -> tuple[list[float], float] | None:
    """Return (features, baseline_hours) or None when the baseline itself cannot produce an ETA."""
    base = baseline.predict_eta(lat, lon, sog, position_at, recent_sogs, now=position_at, stale_after_minutes=10**9)
    if not base.available or base.eta is None:
        return None
    hours = max((base.eta - position_at).total_seconds() / 3600, 0.05)
    usable = [s for s in recent_sogs if s is not None and s >= baseline.MIN_USABLE_SPEED_KN]
    # 0 = heading straight at the port, 1 = heading directly away.
    off = 0.5
    if cog is not None:
        diff = abs((cog - bearing_deg(lat, lon, *PORT_REF) + 180) % 360 - 180)
        off = diff / 180
    row = [
        route_distance_nm(lat, lon), sog if sog is not None else 0.0, median(usable) if usable else 0.0,
        pstdev(usable) if len(usable) >= 3 else 0.0, off, _log(hours),
        float(category == "cargo"), float(category == "tanker"), float(category == "passenger"),
        length_m or 0.0, draught_m or 0.0,
    ]
    return row, hours


def _log(x: float) -> float:
    from math import log
    return log(x)
