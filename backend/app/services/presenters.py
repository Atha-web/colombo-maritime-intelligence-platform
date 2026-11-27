"""Convert ORM rows into API models, attaching provenance labels and freshness (PRD FR-009, FR-012)."""
from __future__ import annotations

from datetime import datetime

from app.classify import category_label, nav_status_label
from app.config import get_settings
from app.geo import distance_to_port_nm
from app.models import PortCall, Vessel
from app.schemas import (LABEL_AIS, LABEL_ESTIMATE, LABEL_INFERRED, LABEL_OFFICIAL, Estimate, EventOut,
                         PortCallOut, PositionOut, TimelineStage, VesselBrief, VesselSummary)

STATUS_LABELS = {
    "expected": "Expected", "approaching": "Approaching", "anchorage": "At anchorage", "berthed": "At berth",
    "departing": "Departing", "departed": "Departed", "cancelled": "Cancelled",
}


def is_stale(position_at: datetime, now: datetime) -> bool:
    return (now - position_at).total_seconds() / 60 > get_settings().stale_after_minutes


def position_out(v: Vessel, now: datetime) -> PositionOut | None:
    if v.lat is None or v.lon is None or v.position_at is None:
        return None
    age = max(0.0, (now - v.position_at).total_seconds() / 60)
    return PositionOut(
        lat=v.lat, lon=v.lon, sog=v.sog, cog=v.cog, heading=v.heading, nav_status=v.nav_status,
        nav_status_label=nav_status_label(v.nav_status), observed_at=v.position_at,
        received_at=v.position_received_at, source=v.position_source, age_minutes=round(age, 1),
        stale=is_stale(v.position_at, now), label=LABEL_AIS)


def vessel_brief(v: Vessel) -> VesselBrief:
    return VesselBrief(imo=v.imo, mmsi=v.mmsi, name=v.name, category=v.category, category_label=category_label(v.category),
                       destination=v.destination, colombo_bound=v.colombo_bound, lk_port=v.lk_port)


def vessel_summary(v: Vessel, now: datetime, call_status: str | None = None) -> VesselSummary:
    return VesselSummary(**vessel_brief(v).model_dump(), position=position_out(v, now), call_status=call_status)


def _est(at: datetime | None, lo: datetime | None, hi: datetime | None, label: str = LABEL_ESTIMATE,
         basis: str | None = None) -> Estimate | None:
    return Estimate(at=at, lower=lo, upper=hi, label=label, basis=basis) if at else None


def _basis(call: PortCall, key: str) -> str | None:
    """Pull the part of prediction_method that describes one prediction."""
    for part in (call.prediction_method or "").split("; "):
        if part.startswith(key):
            return part
    return None


# Which stage is "in progress" for each call status.
_CURRENT_STAGE = {"expected": "approach", "approaching": "arrival", "anchorage": "berth", "berthed": "departure",
                  "departing": "exit"}


def berth_overdue(call: PortCall, now: datetime) -> bool:
    """The scheduled berthing has passed and the lifecycle could not support any new time."""
    return (call.status in ("expected", "approaching", "anchorage") and call.berth_time_scheduled is not None
            and call.berth_time_scheduled <= now and call.berth_time_predicted is None and call.berth_time_actual is None)


def timeline(call: PortCall, overdue: bool = False) -> list[TimelineStage]:
    """Ordered stages with actual (inferred) and predicted (estimate) times kept visibly separate."""
    s = call.status
    ev = {e.event_type: e for e in call.events}
    skipped_anchor = s in ("berthed", "departing", "departed") and not call.anchorage_entry_actual
    approach_at = ev["port_approach"].event_at if "port_approach" in ev else None

    stages = [
        TimelineStage(key="approach", title="Approach (inside 25 nm)", actual=approach_at,
                      note="Approximate 25 nm radius around the Colombo reference point"),
        TimelineStage(key="arrival", title="Arrival at port limits", actual=call.arrival_actual,
                      predicted=_est(call.eta_predicted, call.eta_lower, call.eta_upper, basis=_basis(call, "ETA")),
                      note="Entry to the approximate anchorage / harbour area"),
        TimelineStage(key="anchorage", title="At anchorage", actual=call.anchorage_entry_actual,
                      note="Not used on this call" if skipped_anchor else "Stationary inside the approximate anchorage area"),
        TimelineStage(key="berth", title="Alongside (berthed)", actual=call.berth_time_actual,
                      predicted=_est(call.berth_time_predicted, call.berth_time_lower, call.berth_time_upper, basis=_basis(call, "Berthing")),
                      note="Overdue, awaiting confirmation" if overdue
                      else ("Terminal: " + call.terminal_name) if call.terminal_name
                      else "Stationary inside the approximate harbour area; not an official all-fast time"),
        TimelineStage(key="departure", title="Departs berth", actual=call.departure_actual,
                      predicted=_est(call.departure_predicted, call.departure_lower, call.departure_upper, basis=_basis(call, "Departure")),
                      note="Last stationary report before leaving the harbour area (proxy for last line)"),
        TimelineStage(key="exit", title="Leaves port area", actual=call.port_exit_actual),
    ]
    current = _CURRENT_STAGE.get(s)
    for st in stages:
        if st.actual:
            st.state, st.actual_label, st.predicted = "done", LABEL_INFERRED, None  # an actual replaces any prediction
        elif st.key == "anchorage" and skipped_anchor:
            st.state = "skipped"
        else:
            st.state = "current" if st.key == current else "upcoming"
    return stages


def berth_delay(call: PortCall) -> tuple[int | None, str | None]:
    """Minutes by which berthing is (or is projected to be) later than the scheduled time."""
    if call.berth_time_scheduled is None:
        return None, None
    if call.berth_time_actual is not None:
        return round((call.berth_time_actual - call.berth_time_scheduled).total_seconds() / 60), "actual"
    if call.berth_time_predicted is not None:
        return round((call.berth_time_predicted - call.berth_time_scheduled).total_seconds() / 60), "predicted"
    return None, None


def port_call_out(call: PortCall, now: datetime, *, detail: bool = False) -> PortCallOut:
    v = call.vessel
    pos = position_out(v, now)
    official = call.official
    delay, delay_basis = berth_delay(call)
    return PortCallOut(
        id=call.id, status=call.status, status_label=STATUS_LABELS.get(call.status, call.status),
        vessel=vessel_brief(v), position=pos,
        distance_nm=round(distance_to_port_nm(v.lat, v.lon), 1) if v.lat is not None and call.status in ("expected", "approaching") else None,
        eta_reported=call.eta_reported,
        eta_reported_label=(LABEL_OFFICIAL if official else LABEL_AIS) if call.eta_reported else None,
        eta=_est(call.eta_predicted, call.eta_lower, call.eta_upper, basis=_basis(call, "ETA")),
        eta_ml=_est(call.ml_eta_predicted, call.ml_eta_lower, call.ml_eta_upper, label="EXPERIMENTAL ML ESTIMATE",
                    basis="Machine-learning model trained on US ship movements, not on Colombo"),
        eta_ml_note=call.ml_eta_note,
        arrival_actual=call.arrival_actual, anchorage_entry_actual=call.anchorage_entry_actual,
        berth=_est(call.berth_time_predicted, call.berth_time_lower, call.berth_time_upper, basis=_basis(call, "Berthing")),
        berth_actual=call.berth_time_actual, berth_scheduled=call.berth_time_scheduled,
        berth_delay_minutes=delay, berth_delay_basis=delay_basis,
        departure=_est(call.departure_predicted, call.departure_lower, call.departure_upper, basis=_basis(call, "Departure")),
        departure_actual=call.departure_actual, port_exit_actual=call.port_exit_actual,
        terminal_name=call.terminal_name, berth_code=call.berth_code, source=call.source, official=official,
        confidence=call.confidence, prediction_method=call.prediction_method, updated_at=call.updated_at,
        berth_overdue=berth_overdue(call, now),
        timeline=timeline(call, berth_overdue(call, now)) if detail else None,
        events=[EventOut(event_type=e.event_type, event_at=e.event_at, ingested_at=e.ingested_at, source=e.source,
                         inferred=e.inferred, confidence=e.confidence, detail=e.detail,
                         label=LABEL_INFERRED if e.inferred else LABEL_OFFICIAL) for e in call.events] if detail else None)
