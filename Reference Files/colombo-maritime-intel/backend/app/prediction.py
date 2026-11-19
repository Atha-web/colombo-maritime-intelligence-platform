"""Transparent ETA baseline. This is not an ML model or a navigational route planner."""
from datetime import datetime, timedelta, timezone
from math import asin, cos, radians, sin, sqrt

COLOMBO_LAT = 6.9514
COLOMBO_LON = 79.8478


def haversine_nm(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius_km = 6371.0088
    dlat = radians(lat2 - lat1)
    dlon = radians(lon2 - lon1)
    a = sin(dlat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlon / 2) ** 2
    distance_km = 2 * radius_km * asin(sqrt(a))
    return distance_km / 1.852


def baseline_eta(lat: float, lon: float, speed_knots: float | None) -> dict:
    if speed_knots is None or speed_knots < 1.0:
        return {
            "available": False,
            "reason": "A usable speed-over-ground value is not available.",
            "method": "great_circle_screening_baseline",
        }

    distance = haversine_nm(lat, lon, COLOMBO_LAT, COLOMBO_LON)
    # A simple route allowance is an explicitly disclosed approximation, not a sea-route solver.
    estimated_route_nm = distance * 1.15
    hours = estimated_route_nm / speed_knots
    now = datetime.now(timezone.utc)
    eta = now + timedelta(hours=hours)
    return {
        "available": True,
        "distance_to_colombo_nm_great_circle": round(distance, 1),
        "route_distance_allowance_nm": round(estimated_route_nm, 1),
        "speed_knots_used": round(speed_knots, 1),
        "predicted_arrival_utc": eta.isoformat(),
        "predicted_arrival_sl_time": (eta.astimezone(__import__('zoneinfo').ZoneInfo('Asia/Colombo'))).isoformat(),
        "method": "great_circle_screening_baseline",
        "disclaimer": "Indicative screening estimate only. It does not account for actual sea lanes, weather, traffic separation schemes, speed changes, pilotage, anchorage queues, or port instructions.",
    }
