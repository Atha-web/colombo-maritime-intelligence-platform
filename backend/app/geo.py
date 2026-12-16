"""Geodesy helpers, approximate Colombo geofences and a simple sea-route model.

IMPORTANT: the polygons below are *approximate* hand-drawn outlines, not surveyed port limits.
They are used only to label events as "inferred from AIS". Replace them with authorised
SLPA geometry before relying on them operationally (PRD: do not treat a radius as a boundary).
"""
from __future__ import annotations

from math import asin, atan2, cos, degrees, radians, sin, sqrt

EARTH_RADIUS_NM = 3440.065

PORT_NAME = "Colombo"
PORT_UNLOCODE = "LKCMB"
PORT_REF = (6.9514, 79.8478)  # SLPA published reference point (lat, lon)
APPROACH_RADIUS_NM = 25.0

Point = tuple[float, float]  # (lat, lon)

# The western side follows the South Harbour breakwater as mapped by OpenStreetMap (read 2026-11-26).
HARBOUR_POLYGON: list[Point] = [
    (6.9300, 79.8360), (6.9415, 79.8360), (6.9415, 79.8238), (6.9448, 79.8220), (6.9578, 79.8220),
    (6.9662, 79.8310), (6.9662, 79.8580), (6.9300, 79.8580),
]
# Its eastern side follows the harbour's western edge, so the two neither overlap nor leave a gap there.
ANCHORAGE_POLYGON: list[Point] = [
    (6.880, 79.720), (7.030, 79.720), (7.030, 79.832), (6.9662, 79.832), (6.9662, 79.8310), (6.9578, 79.8220),
    (6.9448, 79.8220), (6.9415, 79.8238), (6.9415, 79.832), (6.880, 79.832),
]

GEOFENCES = [
    {"name": "Colombo harbour (approx.)", "type": "harbour", "polygon": HARBOUR_POLYGON, "approximate": True},
    {"name": "Colombo anchorage (approx.)", "type": "anchorage", "polygon": ANCHORAGE_POLYGON, "approximate": True},
]

# Southern route around Sri Lanka for traffic arriving from the east / Bay of Bengal.
_SOUTH_CHAIN: list[Point] = [(5.60, 80.70), (5.80, 79.90), (6.55, 79.60)]
# Great-circle distance understates real sea-lane distance (bends, traffic separation).
ROUTE_FACTOR = 1.05


def haversine_nm(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = radians(lat1), radians(lat2)
    dphi, dlmb = p2 - p1, radians(lon2 - lon1)
    a = sin(dphi / 2) ** 2 + cos(p1) * cos(p2) * sin(dlmb / 2) ** 2
    return 2 * EARTH_RADIUS_NM * asin(min(1.0, sqrt(a)))


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2, dl = radians(lat1), radians(lat2), radians(lon2 - lon1)
    y = sin(dl) * cos(p2)
    x = cos(p1) * sin(p2) - sin(p1) * cos(p2) * cos(dl)
    return (degrees(atan2(y, x)) + 360) % 360


def destination_point(lat: float, lon: float, bearing: float, dist_nm: float) -> Point:
    d, b = dist_nm / EARTH_RADIUS_NM, radians(bearing)
    p1, l1 = radians(lat), radians(lon)
    p2 = asin(sin(p1) * cos(d) + cos(p1) * sin(d) * cos(b))
    l2 = l1 + atan2(sin(b) * sin(d) * cos(p1), cos(d) - sin(p1) * sin(p2))
    return degrees(p2), (degrees(l2) + 540) % 360 - 180


def point_in_polygon(lat: float, lon: float, polygon: list[Point]) -> bool:
    """Ray casting; polygon is a list of (lat, lon) vertices."""
    inside = False
    n = len(polygon)
    for i in range(n):
        y1, x1 = polygon[i]
        y2, x2 = polygon[(i + 1) % n]
        if (y1 > lat) != (y2 > lat):
            x_cross = (x2 - x1) * (lat - y1) / (y2 - y1) + x1
            if lon < x_cross:
                inside = not inside
    return inside


def distance_to_port_nm(lat: float, lon: float) -> float:
    return haversine_nm(lat, lon, *PORT_REF)


def zone_of(lat: float, lon: float) -> str:
    """Return 'harbour' | 'anchorage' | 'approach' | 'outside' for a position."""
    if point_in_polygon(lat, lon, HARBOUR_POLYGON):
        return "harbour"
    if point_in_polygon(lat, lon, ANCHORAGE_POLYGON):
        return "anchorage"
    if distance_to_port_nm(lat, lon) <= APPROACH_RADIUS_NM:
        return "approach"
    return "outside"


def waypoints_to_port(lat: float, lon: float) -> list[Point]:
    """Intermediate waypoints between a position and the port, avoiding Sri Lanka's landmass."""
    if lon >= 80.65:
        return list(_SOUTH_CHAIN)
    if lon >= 79.95 and lat <= 6.4:
        return _SOUTH_CHAIN[1:]
    return []


def route_distance_nm(lat: float, lon: float) -> float:
    """Approximate sea distance to the Colombo reference point (disclosed approximation)."""
    pts: list[Point] = [(lat, lon), *waypoints_to_port(lat, lon), PORT_REF]
    total = sum(haversine_nm(*a, *b) for a, b in zip(pts, pts[1:]))
    return total * ROUTE_FACTOR
