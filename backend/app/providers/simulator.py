"""Synthetic traffic generator so the whole system can be demonstrated without credentials.

EVERYTHING produced here is fake: vessel names start with "SIM", identifiers are synthetic, and every
row is flagged `is_simulated` so the API/UI label it DEMO DATA and hide it when a live feed is active.
Vessels follow approximate sea lanes into Colombo, wait at anchorage, berth, stay alongside, and sail
again, exercising the real ingestion, lifecycle and prediction code paths end to end.
"""
from __future__ import annotations

import asyncio
import logging
import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import delete

from app.config import get_settings
from app.geo import (ANCHORAGE_POLYGON, HARBOUR_POLYGON, Point, bearing_deg, destination_point,
                     distance_to_port_nm, haversine_nm, route_distance_nm)
from app.models import Vessel
from app.services.feed import FeedWriter
from app.services.ingest import PositionUpdate, StaticUpdate, utcnow

log = logging.getLogger(__name__)
SOURCE = "Simulator (DEMO DATA)"

# Approximate lanes, origin -> a point west of the anchorage / south coast. Not real routing data.
ROUTES: dict[str, list[Point]] = {
    "Singapore": [(1.3, 104.0), (5.9, 95.3), (5.6, 90.0), (5.4, 85.0), (5.45, 81.6), (5.60, 80.70), (5.80, 79.90), (6.55, 79.60)],
    "Suez / Red Sea": [(12.6, 43.4), (12.2, 50.0), (10.8, 60.0), (8.8, 70.0), (7.6, 76.0), (7.0, 79.2)],
    "Jebel Ali": [(25.2, 55.0), (23.0, 61.0), (17.0, 66.5), (11.0, 72.5), (8.2, 77.0), (7.0, 79.2)],
    "Mundra": [(22.7, 69.7), (18.0, 70.5), (12.0, 72.6), (8.5, 76.4), (7.1, 79.2)],
    "Chittagong": [(21.8, 89.5), (16.0, 87.5), (10.5, 83.5), (7.4, 82.0), (5.9, 81.0), (5.60, 80.70), (5.80, 79.90), (6.55, 79.60)],
    "Durban": [(-29.9, 31.5), (-20.0, 50.0), (-8.0, 66.0), (1.5, 74.0), (5.2, 77.8), (6.5, 79.2)],
}
TRANSIT_LANE: list[Point] = [(8.0, 68.0), (6.2, 74.0), (5.6, 80.0), (5.4, 86.0), (5.6, 92.0)]
HARBOUR_ENTRANCE: Point = (6.948, 79.834)
NAME_A = ["NORTHERN", "OCEAN", "SILVER", "GOLDEN", "CORAL", "EASTERN", "PACIFIC", "AMBER", "CRIMSON", "ISLAND", "POLAR", "SUNRISE"]
NAME_B = ["CROWN", "HARMONY", "VOYAGER", "PIONEER", "TRADER", "HORIZON", "SPIRIT", "MERIDIAN", "FORTUNE", "ENDEAVOUR", "STAR", "ORCHID"]
DEST_TEXT = ["COLOMBO", "COLOMBO", "COLOMBO", "LKCMB", "COLOMBO SRI LANKA", "COLOMBO PORT", "SINGAPORE>COLOMBO", "LK CMB"]


def make_imo(seed: int) -> str:
    base = f"{900000 + seed:06d}"
    return base + str(sum(int(d) * w for d, w in zip(base, range(7, 1, -1))) % 10)


def _inside(poly: list[Point], rng: random.Random, shrink: float = 0.2) -> Point:
    lats, lons = [p[0] for p in poly], [p[1] for p in poly]
    la0, la1, lo0, lo1 = min(lats), max(lats), min(lons), max(lons)
    return (rng.uniform(la0 + (la1 - la0) * shrink, la1 - (la1 - la0) * shrink),
            rng.uniform(lo0 + (lo1 - lo0) * shrink, lo1 - (lo1 - lo0) * shrink))


@dataclass
class SimVessel:
    idx: int
    name: str
    ship_type: int
    cruise_kn: float
    route: str
    lat: float = 0.0
    lon: float = 0.0
    sog: float = 0.0
    cog: float = 0.0
    nav: int = 0
    state: str = "inbound"  # inbound | waiting | to_berth | berthed | outbound | transit
    waypoints: list[Point] = field(default_factory=list)
    until: datetime | None = None
    destination: str = "COLOMBO"
    bound: bool = True
    length_m: float = 200.0
    draught_m: float = 10.0
    next_static: datetime | None = None

    @property
    def mmsi(self) -> str:
        return f"7{self.idx:08d}"


class Simulator:
    def __init__(self, count: int | None = None, seed: int | None = None, dwell_scale: float | None = None) -> None:
        s = get_settings()
        self.count = count or s.sim_vessel_count
        self.rng = random.Random(s.sim_seed if seed is None else seed)
        self.dwell_scale = dwell_scale or s.sim_dwell_scale
        self.vessels: list[SimVessel] = []
        self._next_idx = 1
        self._last: datetime | None = None

    # ------------------------------------------------------------ creation
    def _new_identity(self, transit: bool = False) -> SimVessel:
        idx, self._next_idx = self._next_idx, self._next_idx + 1
        r = self.rng.random()
        ship_type = 70 + self.rng.randint(0, 4) if r < 0.62 else 80 + self.rng.randint(0, 3) if r < 0.90 else 60 if r < 0.94 else 90
        cruise = {70: 17.5, 80: 12.5, 60: 19.0, 90: 12.0}[(ship_type // 10) * 10] + self.rng.uniform(-1.5, 1.5)
        v = SimVessel(idx=idx, name=f"SIM {self.rng.choice(NAME_A)} {self.rng.choice(NAME_B)} {idx}", ship_type=ship_type,
                      cruise_kn=cruise, route="transit" if transit else self.rng.choice(list(ROUTES)))
        v.length_m = {7: 280.0, 8: 230.0, 6: 290.0, 9: 160.0}[ship_type // 10] * self.rng.uniform(0.7, 1.1)
        v.draught_m = round(v.length_m / 22, 1)
        v.destination = self.rng.choice(["SINGAPORE", "PORT KLANG", "DUBAI", "COLOMBO>SINGAPORE", "FUJAIRAH"]) if transit \
            else self.rng.choice(DEST_TEXT)
        v.bound = not transit and "COLOMBO" in v.destination.split(">")[-1] or v.destination in ("LKCMB", "LK CMB")
        return v

    def _inbound_path(self, v: SimVessel, remaining_nm: float) -> list[Point]:
        """Waypoints from a point `remaining_nm` before the anchorage entry, onwards to an anchor spot."""
        pts = ROUTES[v.route]
        anchor = _inside(ANCHORAGE_POLYGON, self.rng, 0.25)
        legs = [*pts, anchor]
        total = sum(haversine_nm(*a, *b) for a, b in zip(legs, legs[1:]))
        d = min(remaining_nm, total - 1)
        # walk back from the end by `d` nm to find the start position
        walked = 0.0
        for i in range(len(legs) - 1, 0, -1):
            leg = haversine_nm(*legs[i - 1], *legs[i])
            if walked + leg >= d:
                frac = (d - walked) / leg
                brg = bearing_deg(*legs[i], *legs[i - 1])
                v.lat, v.lon = destination_point(*legs[i], brg, d - walked) if frac <= 1 else legs[i - 1]
                return legs[i:]
            walked += leg
        v.lat, v.lon = legs[0]
        return legs[1:]

    def _spawn_inbound(self, remaining_nm: float, now: datetime) -> SimVessel:
        v = self._new_identity()
        v.waypoints = self._inbound_path(v, remaining_nm)
        v.state, v.sog = "inbound", v.cruise_kn
        v.next_static = now
        return v

    def _spawn_waiting(self, now: datetime) -> SimVessel:
        v = self._new_identity()
        v.lat, v.lon = _inside(ANCHORAGE_POLYGON, self.rng, 0.25)
        v.state, v.sog, v.nav = "waiting", 0.1, 1
        v.until = now + timedelta(hours=self.rng.uniform(0.3, 6.0) * self.dwell_scale)
        v.next_static = now
        return v

    def _spawn_berthed(self, now: datetime) -> SimVessel:
        v = self._new_identity()
        v.lat, v.lon = _inside(HARBOUR_POLYGON, self.rng, 0.25)
        v.state, v.sog, v.nav = "berthed", 0.0, 5
        v.until = now + timedelta(hours=self.rng.uniform(1.0, 20.0) * self.dwell_scale)
        v.next_static = now
        return v

    def _spawn_outbound(self, now: datetime) -> SimVessel:
        v = self._new_identity()
        v.lat, v.lon = _inside(HARBOUR_POLYGON, self.rng, 0.3)
        self._start_outbound(v)
        v.next_static = now
        return v

    def _spawn_transit(self, now: datetime, fresh: bool = False) -> SimVessel:
        v = self._new_identity(transit=True)
        start = 0 if fresh else self.rng.randint(0, len(TRANSIT_LANE) - 2)
        v.lat, v.lon = TRANSIT_LANE[start]
        v.waypoints = list(TRANSIT_LANE[start + 1:])
        v.state, v.sog, v.nav = "transit", v.cruise_kn, 0
        v.next_static = now
        return v

    def _start_outbound(self, v: SimVessel) -> None:
        v.state, v.nav, v.until = "outbound", 0, None
        v.destination, v.bound = self.rng.choice(["SINGAPORE", "PORT KLANG", "JEBEL ALI", "DURBAN"]), False
        v.waypoints = [HARBOUR_ENTRANCE, (6.95, 79.68), *reversed(ROUTES[v.route][-4:])]
        v.sog = 5.0

    def seed(self, now: datetime) -> None:
        n = self.count
        plan = {"outbound": max(1, n // 12), "waiting": max(1, n // 8), "berthed": max(2, n // 6), "transit": max(1, n // 8)}
        inbound = max(1, n - sum(plan.values()))
        # Spread inbound vessels from a few hours out to several days out.
        for i in range(inbound):
            self.vessels.append(self._spawn_inbound(10 + (i / max(1, inbound - 1)) ** 1.6 * 2600 + self.rng.uniform(0, 30), now))
        self.vessels += [self._spawn_waiting(now) for _ in range(plan["waiting"])]
        self.vessels += [self._spawn_berthed(now) for _ in range(plan["berthed"])]
        self.vessels += [self._spawn_outbound(now) for _ in range(plan["outbound"])]
        self.vessels += [self._spawn_transit(now) for _ in range(plan["transit"])]
        self._last = now

    # ------------------------------------------------------------ dynamics
    @staticmethod
    def _path_remaining(v: SimVessel) -> float:
        pts = [(v.lat, v.lon), *v.waypoints]
        return sum(haversine_nm(*a, *b) for a, b in zip(pts, pts[1:]))

    def _move(self, v: SimVessel, dt_s: float) -> None:
        todo = v.sog * dt_s / 3600
        while todo > 0 and v.waypoints:
            tlat, tlon = v.waypoints[0]
            d = haversine_nm(v.lat, v.lon, tlat, tlon)
            if d > 0.001:
                v.cog = bearing_deg(v.lat, v.lon, tlat, tlon)
            if d <= todo:
                v.lat, v.lon, todo = tlat, tlon, todo - d
                v.waypoints.pop(0)
            else:
                v.lat, v.lon = destination_point(v.lat, v.lon, v.cog, todo)
                todo = 0

    def _stay_hours(self, v: SimVessel) -> float:
        lo, hi = {7: (12, 30), 8: (18, 36), 6: (6, 12)}.get(v.ship_type // 10, (10, 24))
        return self.rng.uniform(lo, hi) * self.dwell_scale

    def _wait_hours(self, v: SimVessel) -> float:
        lo, hi = {7: (1.5, 9), 8: (3, 14), 6: (0.2, 1)}.get(v.ship_type // 10, (1.5, 9))
        return self.rng.uniform(lo, hi) * self.dwell_scale

    def _step_vessel(self, v: SimVessel, now: datetime, dt: float) -> bool:
        """Advance one vessel. Returns False when it should be retired and replaced."""
        if v.state == "inbound":
            rem = self._path_remaining(v)
            v.sog = 5.0 if rem < 3 else min(v.cruise_kn, 9.0) if rem < 15 else v.cruise_kn + self.rng.gauss(0, 0.25)
            self._move(v, dt)
            if not v.waypoints:
                v.state, v.sog, v.nav = "waiting", 0.1, 1
                v.until = now + timedelta(hours=self._wait_hours(v))
        elif v.state == "waiting":
            v.sog = max(0.0, abs(self.rng.gauss(0.15, 0.1)))
            if v.until and now >= v.until:
                v.state, v.nav, v.sog = "to_berth", 0, 5.0
                v.waypoints = [HARBOUR_ENTRANCE, _inside(HARBOUR_POLYGON, self.rng, 0.25)]
        elif v.state == "to_berth":
            self._move(v, dt)
            if not v.waypoints:
                v.state, v.sog, v.nav = "berthed", 0.0, 5
                v.until = now + timedelta(hours=self._stay_hours(v))
        elif v.state == "berthed":
            v.sog = 0.0
            if v.until and now >= v.until:
                self._start_outbound(v)
        elif v.state in ("outbound", "transit"):
            if v.state == "outbound":
                v.sog = min(v.cruise_kn, 8.0 if distance_to_port_nm(v.lat, v.lon) < 6 else v.cruise_kn) + self.rng.gauss(0, 0.2)
            else:
                v.sog = v.cruise_kn + self.rng.gauss(0, 0.25)
            self._move(v, dt)
            if v.state == "outbound" and distance_to_port_nm(v.lat, v.lon) > 70:
                return False
            if v.state == "transit" and not v.waypoints:
                return False
        return True

    def _reported_eta(self, v: SimVessel, now: datetime) -> datetime | None:
        if v.state != "inbound" or not v.bound or v.sog < 3:
            return None
        hours = route_distance_nm(v.lat, v.lon) / v.sog + self.rng.uniform(-2.0, 3.0)  # master's estimate is imperfect
        eta = now + timedelta(hours=max(1.0, hours))
        return eta.replace(minute=0, second=0, microsecond=0)

    def tick(self, now: datetime) -> tuple[list[StaticUpdate], list[PositionUpdate]]:
        if not self.vessels:
            self.seed(now)
        dt = max(0.0, (now - (self._last or now)).total_seconds())
        self._last = now
        statics: list[StaticUpdate] = []
        positions: list[PositionUpdate] = []
        survivors: list[SimVessel] = []
        replaced_transit = replaced_inbound = 0
        for v in self.vessels:
            if self._step_vessel(v, now, dt):
                survivors.append(v)
            elif v.state == "transit":
                replaced_transit += 1
            else:
                replaced_inbound += 1
        for _ in range(replaced_transit):
            survivors.append(self._spawn_transit(now, fresh=True))
        for _ in range(replaced_inbound):  # a new arrival appears far out, keeping traffic continuous
            survivors.append(self._spawn_inbound(self.rng.uniform(1200, 2600), now))
        self.vessels = survivors

        for v in self.vessels:
            if v.next_static is None or now >= v.next_static:
                statics.append(StaticUpdate(
                    mmsi=v.mmsi, source=SOURCE, name=v.name, imo=make_imo(v.idx), callsign=f"SIM{v.idx:03d}",
                    ship_type=v.ship_type, length_m=round(v.length_m), beam_m=round(v.length_m / 6.5),
                    draught_m=v.draught_m, destination=v.destination, eta=self._reported_eta(v, now), simulated=True))
                v.next_static = now + timedelta(seconds=360)
            positions.append(PositionUpdate(
                mmsi=v.mmsi, lat=v.lat, lon=v.lon, observed_at=now, source=SOURCE, sog=round(v.sog, 1),
                cog=round(v.cog % 360, 1), heading=int(v.cog % 360), nav_status=v.nav, name=v.name, simulated=True))
        return statics, positions


def purge_simulated() -> int:
    """Remove all simulated rows (positions, port calls, events cascade at the database level)."""
    from app.db import session_scope

    with session_scope() as db:
        return db.execute(delete(Vessel).where(Vessel.is_simulated.is_(True))).rowcount or 0


async def run(stop: asyncio.Event, writer: FeedWriter) -> None:
    sim = Simulator()
    await asyncio.to_thread(purge_simulated)
    log.warning("Simulator feed active: all vessels are SYNTHETIC demo data")
    while not stop.is_set():
        statics, positions = sim.tick(utcnow())
        for u in (*statics, *positions):
            writer.submit(u)
        try:
            await asyncio.wait_for(stop.wait(), timeout=get_settings().sim_tick_s)
        except TimeoutError:
            pass
