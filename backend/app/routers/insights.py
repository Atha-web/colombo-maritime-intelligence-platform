"""Berth monitor and analytics endpoints (PRD section 7: Berth monitor, Analytics; PDF section 10 response envelope)."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from statistics import median
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import public_vessel_filter
from app.models import DataSource, PortCall, ScheduledCall, Vessel
from app.routers.port import FAR_FUTURE, _load_calls, accuracy
from app.services.durations import MIN_SAMPLES
from app.services.ingest import utcnow
from app.services.lifecycle import SCHEDULE_GRACE
from app.services.presenters import port_call_out
from app.services.slpa import SAGT_SOURCE, SHEET_TERMINALS, TERMINALS, terminal_for

router = APIRouter(prefix="/api/v1/port/colombo", tags=["insights"])
SLT = ZoneInfo("Asia/Colombo")
UNASSIGNED = "Terminal not reported"


def envelope(db: Session, now: datetime) -> dict:
    """PDF section 10: every response says how fresh it is and which sources stand behind it."""
    latest = db.scalar(select(func.max(Vessel.position_at)))
    names = [n for (n,) in db.execute(select(DataSource.name).where(DataSource.status != "not_configured")).all()]
    return {"as_of": now, "data_age_seconds": int((now - latest).total_seconds()) if latest else None, "sources": names}


def _scheduled_out(s: ScheduledCall) -> dict:
    return {"name": s.vessel_name, "eta": s.eta, "scheduled_berth": s.etb, "berth_code": s.berth_code,
            "terminal_name": SHEET_TERMINALS.get(s.source) or terminal_for(s.berth_code), "service": s.service,
            "reference": s.source_reference, "source": s.source, "status": "awaiting_ais",
            "label": "OFFICIAL PORT DATA" if s.source in SHEET_TERMINALS else "PROVIDER ESTIMATE"}


def _matched_listing(c: PortCall, now: datetime) -> dict | None:
    """A matched ship's sheet entry, shaped like a waiting one, if the sheet has it at berth or its time has passed."""
    def due(t: datetime | None) -> bool:
        return t is not None and now - SCHEDULE_GRACE <= t <= now

    at_berth = due(c.sheet_at_berth_at)
    berth_due = not at_berth and due(c.berth_time_scheduled)
    arrival_due = not at_berth and c.source == SAGT_SOURCE and due(c.eta_reported)  # SAGT gives no berthing time
    if not (at_berth or berth_due or arrival_due):
        return None
    return {"name": c.vessel.name, "eta": c.eta_reported if arrival_due else None,
            "scheduled_berth": c.berth_time_scheduled if berth_due else None, "berth_code": c.berth_code,
            "terminal_name": c.terminal_name, "service": None, "reference": c.source_reference, "source": c.source,
            "status": "matched", "label": "OFFICIAL PORT DATA"}


@router.get("/berth-monitor", summary="Occupancy by terminal, anchorage queue and upcoming berthings")
def berth_monitor(db: Session = Depends(get_db)) -> dict:
    now = utcnow()
    alongside = _load_calls(db, PortCall.status.in_(("berthed", "departing")), limit=300)
    waiting = _load_calls(db, PortCall.status == "anchorage", limit=300)
    inbound = _load_calls(db, PortCall.status.in_(("expected", "approaching")), limit=300)

    by_terminal: dict[str, list[PortCall]] = {name: [] for name in TERMINALS.values()}  # every terminal, even when empty
    for c in alongside:
        by_terminal.setdefault(c.terminal_name or terminal_for(c.berth_code) or UNASSIGNED, []).append(c)
    # Scheduled ships AIS has not reported yet still belong on this page: the programme is the only source for them.
    # Per terminal: ships marked AT BERTH (no times) or whose sheet time has passed. Not AIS-confirmed.
    horizon = now + timedelta(hours=48)
    listed: dict[str, list[dict]] = defaultdict(list)
    awaiting = []
    for x in sorted(db.scalars(select(ScheduledCall)), key=lambda x: x.etb or x.eta or FAR_FUTURE):
        arrival_only_due = x.source == SAGT_SOURCE and x.eta is not None and x.eta <= now  # SAGT gives no berthing time
        if (x.etb is None and x.eta is None) or (x.etb is not None and x.etb <= now) or arrival_only_due:
            out = _scheduled_out(x)
            listed[out["terminal_name"] or UNASSIGNED].append(out)
        elif now - timedelta(hours=12) <= (x.etb or x.eta) <= horizon:
            awaiting.append(x)
    # Ships AIS has matched leave the waiting list, so take their sheet entry from the port call.
    # Berthed and departing calls are excluded: they already show as alongside.
    for c in db.scalars(select(PortCall).where(PortCall.source.in_(SHEET_TERMINALS), PortCall.off_sheet.is_not(True),
                                               PortCall.status.in_(("expected", "approaching", "anchorage")))):
        if entry := _matched_listing(c, now):
            listed[entry["terminal_name"] or UNASSIGNED].append(entry)
    terminals = [{"name": name, "count": len(cs), "listed": listed.get(name, []),
                  "vessels": [port_call_out(c, now) for c in sorted(cs, key=lambda c: c.berth_time_actual or FAR_FUTURE)]}
                 for name, cs in sorted(by_terminal.items(), key=lambda kv: kv[0] == UNASSIGNED)]

    def berth_key(c: PortCall) -> datetime:
        return c.berth_time_scheduled or c.berth_time_predicted or FAR_FUTURE

    upcoming = sorted((c for c in inbound + waiting if berth_key(c) <= horizon), key=berth_key)
    return {**envelope(db, now), "alongside": len(alongside), "at_anchorage": len(waiting),
            "awaiting_ais": [_scheduled_out(x) for x in awaiting],
            "terminals": terminals,
            "anchorage": [port_call_out(c, now) for c in sorted(waiting, key=lambda c: c.anchorage_entry_actual or FAR_FUTURE)],
            "upcoming": [port_call_out(c, now) for c in upcoming[:30]],
            "note": "A ship's terminal and berth appear only when a port schedule or data provider supplies them; "
                    "ships on a terminal's sheet are listed under that terminal. Berthing times are inferred from AIS unless labelled "
                    "OFFICIAL PORT DATA. An empty terminal means no ship was detected, not that it is vacant. "
                    "Not an official berth allocation."}


def _stats(values: list[float]) -> dict:
    return {"samples": len(values), "median_hours": round(median(values), 1) if len(values) >= MIN_SAMPLES else None}


@router.get("/analytics", summary="Traffic, waiting times, berth durations and prediction accuracy")
def analytics(days: int = 7, db: Session = Depends(get_db)) -> dict:
    days = max(1, min(days, 30))
    now = utcnow()
    since = now - timedelta(days=days)

    status_counts = dict(db.execute(select(PortCall.status, func.count(PortCall.id)).join(Vessel, Vessel.id == PortCall.vessel_id)
                                    .where(*public_vessel_filter()).group_by(PortCall.status)).all())

    arrivals: Counter[str] = Counter()
    departures: Counter[str] = Counter()
    for (at,) in db.execute(select(PortCall.arrival_actual).where(PortCall.arrival_actual >= since)).all():
        arrivals[at.astimezone(SLT).date().isoformat()] += 1
    for (at,) in db.execute(select(PortCall.port_exit_actual).where(PortCall.port_exit_actual >= since)).all():
        departures[at.astimezone(SLT).date().isoformat()] += 1
    day_list = [(now - timedelta(days=i)).astimezone(SLT).date().isoformat() for i in range(days - 1, -1, -1)]

    rows = db.execute(select(Vessel.category, PortCall.arrival_actual, PortCall.berth_time_actual, PortCall.departure_actual,
                             PortCall.berth_time_scheduled)
                      .join(Vessel, Vessel.id == PortCall.vessel_id)).all()
    waits: dict[str, list[float]] = defaultdict(list)
    stays: dict[str, list[float]] = defaultdict(list)
    delays: list[float] = []
    for cat, arr, berth, dep, sched in rows:
        if arr and berth and berth > arr:
            waits[cat].append((berth - arr).total_seconds() / 3600)
        if berth and dep and dep > berth:
            stays[cat].append((dep - berth).total_seconds() / 3600)
        if sched and berth:
            delays.append((berth - sched).total_seconds() / 3600)
    cats = sorted(set(waits) | set(stays))

    return {**envelope(db, now), "period_days": days,
            "status_counts": status_counts,
            "daily": [{"date": d, "arrivals": arrivals.get(d, 0), "departures": departures.get(d, 0)} for d in day_list],
            "durations": [{"category": c, "wait": _stats(waits[c]), "stay": _stats(stays[c])} for c in cats],
            "schedule_delay": _stats(delays),
            "accuracy": accuracy(db),
            "limitations": f"A median is shown only with at least {MIN_SAMPLES} samples. Times are inferred from AIS and approximate "
                           "geofences, so these figures measure consistency, not official port performance."}


@router.get("/scheduled", summary="Ships on a port schedule that AIS has not reported yet")
def scheduled(db: Session = Depends(get_db)) -> dict:
    now = utcnow()
    rows = db.scalars(select(ScheduledCall)).all()
    rows = sorted(rows, key=lambda s: s.etb or s.eta or FAR_FUTURE)
    return {**envelope(db, now), "count": len(rows), "ships": [_scheduled_out(s) for s in rows],
            "note": "These ships are on a berthing programme (or a scheduling provider's list, labelled PROVIDER "
                    "ESTIMATE) but no AIS position has been received for them yet. They move to the normal tracking "
                    "views automatically once AIS reports them."}
