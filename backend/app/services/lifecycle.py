"""Port-call lifecycle engine for Colombo.

Turns the latest AIS state of each relevant vessel into a port call with stages

    expected -> approaching -> (anchorage) -> berthed -> departing -> departed      (or cancelled)

and keeps three predictions current for each call: arrival ETA, berthing time and departure time.

Everything derived here from AIS and geofences is labelled *inferred* (PRD FR-019/FR-023); times
from an authorised schedule are flagged *official* and never overwritten by model output.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.orm import Session

from app import eta as eta_model
from app.config import get_settings
from app.ml import arrival as ml_arrival
from app.geo import HARBOUR_POLYGON, point_in_polygon, route_distance_nm, zone_of
from app.models import PortCall, PortEvent, Position, Prediction, Vessel
from app.services.eta_service import eta_for_vessel, recent_speeds
from app.services.durations import Duration, expected_stay, PILOTAGE_HOURS, expected_wait, observed_schedule_delay
from app.services.ingest import utcnow

log = logging.getLogger(__name__)

ACTIVE = ("expected", "approaching", "anchorage", "berthed", "departing")
TERMINAL = ("departed", "cancelled")
ANCHOR_SOG_KN = 1.5      # anchored vessels swing/drift
BERTH_SOG_KN = 0.8
REOPEN_GUARD = timedelta(hours=72)
SCHEDULE_GRACE = timedelta(hours=72)  # a sheet entry stays current this long after its time
LOST_CONTACT = timedelta(hours=72)
GAP_LOST_CONTACT = timedelta(days=10)  # ships last seen >300 nm out are assumed to be crossing a coverage gap
DEPARTING_LOST = timedelta(hours=6)
SNAPSHOT_DELTA = timedelta(minutes=15)
PRUNE_CHUNK = 5000


# ---------------------------------------------------------------- helpers
def _stationary(v: Vessel, threshold: float) -> bool:
    if v.sog is not None:
        return v.sog <= threshold
    return v.nav_status in (1, 5)


def _add_event(call: PortCall, etype: str, at: datetime, now: datetime, source: str = "AIS inference",
               inferred: bool = True, confidence: str = "medium", detail: str | None = None) -> None:
    if any(e.event_type == etype for e in call.events):
        return
    call.events.append(PortEvent(event_type=etype, event_at=at, ingested_at=now, source=source,
                                 inferred=inferred, confidence=confidence, detail=detail))


def _open_call(db: Session, vessel_id: int) -> PortCall | None:
    return db.scalar(select(PortCall).where(PortCall.vessel_id == vessel_id, PortCall.status.in_(ACTIVE))
                     .order_by(PortCall.opened_at.desc()))


def _last_closed(db: Session, vessel_id: int) -> PortCall | None:
    return db.scalar(select(PortCall).where(PortCall.vessel_id == vessel_id, PortCall.status.in_(TERMINAL))
                     .order_by(PortCall.closed_at.desc()))


def _movement_start(db: Session, v: Vessel) -> datetime:
    """Approximate when a berthed vessel started moving: its last stationary report inside the harbour."""
    rows = db.execute(select(Position.observed_at, Position.sog, Position.lat, Position.lon)
                      .where(Position.vessel_id == v.id, Position.observed_at <= v.position_at)
                      .order_by(Position.observed_at.desc()).limit(200)).all()
    for at, sog, lat, lon in rows:
        if sog is not None and sog <= BERTH_SOG_KN and point_in_polygon(lat, lon, HARBOUR_POLYGON):
            return at
    return v.position_at


def release_schedule_binding(v: Vessel) -> None:
    """Visit over or cancelled: drop a schedule-derived Colombo mark. A new sheet row or AIS destination re-marks it."""
    if (v.colombo_bound_basis or "").startswith("Port schedule"):
        v.colombo_bound, v.colombo_bound_basis = False, None


def cancel_call(call: PortCall, now: datetime, detail: str) -> None:
    _close(call, "cancelled", now)
    _add_event(call, "cancelled", now, now, detail=detail)
    release_schedule_binding(call.vessel)


def _clear_ml(call: PortCall) -> None:
    call.ml_eta_predicted = call.ml_eta_lower = call.ml_eta_upper = call.ml_eta_note = None


def _close(call: PortCall, status: str, now: datetime) -> None:
    call.status, call.closed_at, call.stationary_since = status, now, None
    call.eta_predicted = call.eta_lower = call.eta_upper = None
    _clear_ml(call)
    if status == "cancelled":
        for f in ("berth_time", "departure"):
            for suffix in ("predicted", "lower", "upper"):
                setattr(call, f"{f}_{suffix}", None)


# ---------------------------------------------------------------- state machine
def _advance(db: Session, v: Vessel, call: PortCall, now: datetime, dwell: timedelta) -> None:
    obs, zone = v.position_at, zone_of(v.lat, v.lon)
    if not call.official and v.reported_eta:
        call.eta_reported = v.reported_eta
    status = call.status

    # Contact loss.
    age = now - obs
    limit = GAP_LOST_CONTACT if route_distance_nm(v.lat, v.lon) >= 300 else LOST_CONTACT
    due = call.berth_time_scheduled or call.eta_reported
    on_schedule = call.official and not call.off_sheet and any(
        t is not None and t > now - SCHEDULE_GRACE for t in (due, call.sheet_at_berth_at))
    if status in ("expected", "approaching") and age > limit and not on_schedule:  # no AIS is normal near Colombo
        _close(call, "cancelled", now)
        _add_event(call, "lost_contact", now, now, detail="No position received for an extended period")
        return
    if status == "departing" and age > DEPARTING_LOST:
        _close(call, "departed", now)
        call.port_exit_actual = call.departure_actual or obs
        _add_event(call, "port_exit", call.port_exit_actual, now, confidence="low",
                   detail="Contact lost after departure; exit time not observed")
        return

    if status in ("expected", "approaching"):
        if not v.colombo_bound and not call.official and zone == "outside":
            _close(call, "cancelled", now)
            _add_event(call, "cancelled", now, now, detail="AIS destination no longer indicates Colombo")
            return
        if status == "expected" and zone != "outside":
            call.status = status = "approaching"
            _add_event(call, "port_approach", obs, now, detail="Entered 25 nm approach zone (approximate)")
        if zone in ("anchorage", "harbour") and call.arrival_actual is None:
            call.arrival_actual = obs
            _add_event(call, "port_arrival", obs, now, detail="Entered the (approximate) Colombo anchorage/harbour area")

    if status in ("expected", "approaching", "anchorage"):
        wants = (zone == "harbour" and _stationary(v, BERTH_SOG_KN)) or \
                (zone == "anchorage" and status != "anchorage" and _stationary(v, ANCHOR_SOG_KN))
        if wants:
            call.stationary_since = call.stationary_since or obs
        else:
            call.stationary_since = None
        since = call.stationary_since
        if since is not None:
            corroborated = (zone == "harbour" and v.nav_status == 5) or (zone == "anchorage" and v.nav_status == 1)
            if corroborated or obs - since >= dwell:
                at = since
                call.arrival_actual = call.arrival_actual or at
                call.stationary_since = None
                if zone == "harbour":
                    call.status = status = "berthed"
                    call.berth_time_actual = at
                    _add_event(call, "berthed", at, now, confidence="high" if v.nav_status == 5 else "medium",
                               detail="Stationary inside the (approximate) harbour area; not an official all-fast time")
                else:
                    call.status = status = "anchorage"
                    call.anchorage_entry_actual = at
                    _add_event(call, "anchorage_arrival", at, now, confidence="high" if v.nav_status == 1 else "medium",
                               detail="Stationary inside the (approximate) anchorage area")

    if status == "anchorage" and zone == "outside":
        _close(call, "cancelled", now)
        _add_event(call, "cancelled", now, now, detail="Left the port area without berthing")
        return

    if status == "berthed" and zone != "harbour":
        call.status = status = "departing"
        call.departure_actual = _movement_start(db, v)
        _add_event(call, "last_line", call.departure_actual, now, confidence="medium",
                   detail="Left the harbour area; time is the last stationary report (proxy for last line)")

    if status == "departing" and zone == "outside":
        _close(call, "departed", now)
        call.port_exit_actual = obs
        _add_event(call, "port_exit", obs, now, detail="Left the 25 nm approach zone")


# ---------------------------------------------------------------- predictions
def _snapshot(db: Session, call: PortCall, kind: str, when: datetime | None, lo: datetime | None,
              hi: datetime | None, method: str, inputs: dict, now: datetime) -> None:
    if when is None:
        return
    last = db.scalar(select(Prediction).where(Prediction.port_call_id == call.id, Prediction.kind == kind)
                     .order_by(Prediction.generated_at.desc()).limit(1))
    if last and abs(last.predicted_for - when) < SNAPSHOT_DELTA and (now - last.generated_at) < timedelta(hours=2):
        return
    db.add(Prediction(port_call_id=call.id, kind=kind, generated_at=now, predicted_for=when, lower=lo,
                      upper=hi, method=method, inputs=json.dumps(inputs, default=str)))


def _band(base: datetime, d: Duration) -> tuple[datetime, datetime, datetime]:
    h = d.hours
    return base + timedelta(hours=h), base + timedelta(hours=h * (1 - d.spread)), base + timedelta(hours=h * (1 + d.spread))


def _predict(db: Session, v: Vessel, call: PortCall, now: datetime, dur_cache: dict | None = None) -> None:
    # An observed (inferred) time replaces the prediction for that stage.
    if call.berth_time_actual:
        call.berth_time_predicted = call.berth_time_lower = call.berth_time_upper = None
    if call.departure_actual:
        call.departure_predicted = call.departure_lower = call.departure_upper = None
    if call.status in TERMINAL or call.status == "departing":
        return
    if call.status in ("expected", "approaching") and call.arrival_actual is None:
        ml = ml_arrival.predict(v, recent_speeds(db, v, now), now)  # experimental: never feeds berthing or departure
        call.ml_eta_predicted, call.ml_eta_lower, call.ml_eta_upper, call.ml_eta_note = ml.eta, ml.lower, ml.upper, ml.note
    else:
        _clear_ml(call)
    wait = expected_wait(db, v.category, dur_cache)
    stay = expected_stay(db, v.category, dur_cache)
    methods: list[str] = []

    eta_est = eta_model.EtaResult(available=False)
    if call.status in ("expected", "approaching") and call.arrival_actual is None:
        eta_est = eta_for_vessel(db, v, now)
        if eta_est.available:
            call.eta_predicted, call.eta_lower, call.eta_upper = eta_est.eta, eta_est.lower, eta_est.upper
            methods.append(f"ETA: {eta_est.method}")
            _snapshot(db, call, "eta", eta_est.eta, eta_est.lower, eta_est.upper, eta_est.method,
                      {"distance_nm": eta_est.distance_nm, "speed_kn": eta_est.speed_kn_used}, now)
        else:
            call.eta_predicted = call.eta_lower = call.eta_upper = None
    elif call.arrival_actual is not None:
        call.eta_predicted = call.eta_lower = call.eta_upper = None

    # --- berthing time
    berth_method, berth_note = "arrival-plus-wait-v1", f"arrival + wait ({wait.basis})"
    if call.status in ("expected", "approaching", "anchorage"):
        if call.berth_time_scheduled is not None:
            # Port-schedule berthing, corrected by how late/early Colombo calls actually ran, and never earlier
            # than physically possible (predicted arrival + pilotage) or than "soon".
            delay = observed_schedule_delay(db, v.category, dur_cache)
            base = call.berth_time_scheduled + timedelta(hours=delay[0] if delay else 0.0)
            if eta_est.available and not eta_est.stale:  # an old position must not override the port's schedule
                base = max(base, eta_est.eta + timedelta(hours=PILOTAGE_HOURS))
            earliest = None
            if call.arrival_actual is None and v.position_at is not None:
                earliest = eta_model.earliest_arrival(v.lat, v.lon, v.position_at) + timedelta(hours=PILOTAGE_HOURS)
            heard = v.position_at is not None and now - v.position_at <= timedelta(minutes=get_settings().stale_after_minutes)
            # Overdue: every time we can support has passed and nothing recent says where the ship is. "now + 45 min"
            # would then slide forward forever, so no time is given.
            if not heard and max(base, earliest or base, call.berth_time_scheduled) <= now:
                est = lo = hi = None
            else:
                floor = max(now + timedelta(minutes=45), earliest or now)
                base = max(base, floor)
                half = timedelta(hours=max(1.0, 0.25 * (base - now).total_seconds() / 3600))
                est, lo, hi = base, max(base - half, now + timedelta(minutes=20), floor - timedelta(minutes=25)), base + half
            # An old estimate that contradicts the berthing, or outlives an overdue one, is hidden.
            if eta_est.available and eta_est.stale and (est is None or eta_est.eta > est):
                call.eta_predicted = call.eta_lower = call.eta_upper = None
                methods = [m for m in methods if not m.startswith("ETA")]
                eta_est = eta_model.EtaResult(available=False)
            berth_method = "slpa-etb-v1"
            berth_note = (f"Port-schedule berthing + median observed delay {delay[0]:+.1f} h over {delay[1]} calls" if delay
                          else "Port-schedule berthing (no delay history yet)")
        elif call.anchorage_entry_actual or call.arrival_actual:
            base = call.arrival_actual or call.anchorage_entry_actual
            est, lo, hi = _band(base, wait)
            floor = now + timedelta(hours=0.75)
            est, lo, hi = max(est, floor), max(lo, now + timedelta(minutes=20)), max(hi, floor + timedelta(hours=1))
        elif eta_est.available:
            e0, l0, u0 = eta_est.eta, eta_est.lower, eta_est.upper
            est = e0 + timedelta(hours=wait.hours)
            lo = l0 + timedelta(hours=wait.hours * (1 - wait.spread))
            hi = u0 + timedelta(hours=wait.hours * (1 + wait.spread))
        else:
            est = lo = hi = None
        if est is not None:
            call.berth_time_predicted, call.berth_time_lower, call.berth_time_upper = est, lo, hi
            methods.append(f"Berthing: {berth_note}")
            _snapshot(db, call, "berth", est, lo, hi, berth_method, {"wait_h": round(wait.hours, 1), "basis": berth_note}, now)
        else:
            call.berth_time_predicted = call.berth_time_lower = call.berth_time_upper = None
            call.departure_predicted = call.departure_lower = call.departure_upper = None  # it depended on the berthing

    # --- departure time
    base_time = call.berth_time_actual or call.berth_time_predicted
    if base_time is not None and call.departure_actual is None:
        est, lo, hi = _band(base_time, stay)
        if call.berth_time_actual is None and call.berth_time_upper is not None:
            hi = call.berth_time_upper + timedelta(hours=stay.hours * (1 + stay.spread))
            lo = (call.berth_time_lower or base_time) + timedelta(hours=stay.hours * (1 - stay.spread))
        floor = now + timedelta(minutes=30)
        est, lo, hi = max(est, floor), max(lo, now + timedelta(minutes=15)), max(hi, floor + timedelta(hours=1))
        call.departure_predicted, call.departure_lower, call.departure_upper = est, lo, hi
        methods.append(f"Departure: berthing + stay ({stay.basis})")
        _snapshot(db, call, "departure", est, lo, hi, "berth-plus-stay-v1", {"stay_h": round(stay.hours, 1), "basis": stay.basis}, now)

    if methods:
        call.prediction_method = "; ".join(methods)
        # Confidence describes the *next* event: the ETA model's own rating before arrival, otherwise
        # whether the wait/stay durations are measured at Colombo (medium) or generic priors (low).
        if eta_est.available:
            call.confidence = eta_est.confidence
        else:
            call.confidence = "medium" if (wait.observed and stay.observed) else "low"
    else:
        call.prediction_method = call.confidence = None


# ---------------------------------------------------------------- entry points
def _candidates(db: Session) -> list[Vessel]:
    near = and_(Vessel.lat.between(6.45, 7.45), Vessel.lon.between(79.4, 80.3))
    open_ids = select(PortCall.vessel_id).where(PortCall.status.in_(ACTIVE))
    return list(db.scalars(select(Vessel).where(
        Vessel.is_commercial.is_(True), Vessel.position_at.is_not(None),
        or_(Vessel.colombo_bound.is_(True), near, Vessel.id.in_(open_ids)))).all())


def run_cycle(db: Session, now: datetime | None = None) -> dict[str, int]:
    """Advance every relevant vessel once. The caller commits."""
    now = now or utcnow()
    settings = get_settings()
    dwell = timedelta(minutes=settings.stationary_dwell_minutes)
    opened = processed = 0
    dur_cache: dict = {}
    for v in _candidates(db):
        call = _open_call(db, v.id)
        zone = zone_of(v.lat, v.lon)
        is_new = call is None
        if call is None:
            closed = _last_closed(db, v.id)
            recently_done = closed is not None and closed.closed_at and now - closed.closed_at < REOPEN_GUARD
            parked = zone in ("anchorage", "harbour") and _stationary(v, ANCHOR_SOG_KN)
            # Stale "COLOMBO" destination text on a vessel that just left must not reopen a call.
            if not (parked or (v.colombo_bound and not recently_done)):
                continue
            call = PortCall(vessel_id=v.id, status="expected", opened_at=now, updated_at=now,
                            source="AIS destination" if v.colombo_bound else "AIS inference",
                            source_reference=v.colombo_bound_basis, eta_reported=v.reported_eta)
            db.add(call)
            db.flush()
            opened += 1
        _advance(db, v, call, now, dwell)
        if call.status in TERMINAL:
            release_schedule_binding(v)
        if is_new and zone != "outside":
            # We only started watching after the vessel was already here, so event times are lower bounds.
            for e in call.events:
                if e.ingested_at == now:
                    e.confidence = "low"
                    e.detail = f"{e.detail or ''} [first observed in this area; the true time was earlier]".strip()
        _predict(db, v, call, now, dur_cache)
        call.updated_at = now
        processed += 1
    db.flush()
    return {"processed": processed, "opened": opened}


def prune(db: Session, now: datetime | None = None) -> int:
    """Retention: drop old position history (PRD NFR-015/legal retention)."""
    now = now or utcnow()
    days = get_settings().position_retention_days
    cutoff = now - timedelta(days=days)
    total = 0
    while True:  # chunked so the SQLite write lock is never held long enough to stall the AIS writer
        ids = db.scalars(select(Position.id).where(Position.observed_at < cutoff).limit(PRUNE_CHUNK)).all()
        if not ids:
            break
        db.execute(delete(Position).where(Position.id.in_(ids)))
        db.commit()
        total += len(ids)
    # Ships nobody has heard from for the retention period and that never had a port call or schedule entry.
    gone = db.execute(delete(Vessel).where(func.coalesce(Vessel.position_at, Vessel.updated_at) < cutoff,
                                           Vessel.id.not_in(select(PortCall.vessel_id)))).rowcount or 0
    return total + gone
