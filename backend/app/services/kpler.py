"""Kpler / MarineTraffic container-logistics connector: upcoming vessel calls at Colombo.

Docs: https://container-tracking.marinetraffic.com/ (same product as developers.kpler.com/spec/container-tracking).
PAID (annual subscription, key from Kpler sales); off unless KPLER_POLL_ENABLED=true and KPLER_API_KEY is set.

It uses only `GET /shipping/calls?filter[port.unlocode]=LKCMB&filter[status]=future`: calls that are planned at the port,
each with a planned arrival (`arrival.timestampUtc`), a vessel, and (once known) terminal and berth. These become:
  * a normal Colombo port call (ETA reported by the provider) when the vessel is already known from AIS, or
  * an "awaiting AIS" entry (ScheduledCall, labelled PROVIDER ESTIMATE) when it is not; it is promoted automatically
    once AIS reports a ship with that name.
The SLPA berthing programme always wins: Kpler never overwrites an SLPA-sourced call or schedule entry.
Container/bill-of-lading tracking (/tracking-requests, /shipments) is deliberately not used: this platform tracks ships.

The public docs show the call fields (id, status, arrival/departure {status, timestampUtc}, relationships vessel, terminal,
port, berth) but not the vessel resource's attribute names, so the parser reads name/imo/mmsi defensively from the
sideloaded `included` vessel and ignores a call it cannot name.
"""
from __future__ import annotations

import json
import logging
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.classify import normalize_name
from app.models import DataSource, PortCall, ScheduledCall, Vessel
from app.services.ingest import record_source, utcnow
from app.services.lifecycle import ACTIVE
from app.services.slpa import SOURCE as SLPA_SOURCE
from app.services.slpa import STALE_ROW

log = logging.getLogger(__name__)
SOURCE = "Kpler Container Tracking"
KIND = "port_schedule"
BASE_URL = "https://api.kpler.com/v1/logistics/containers"
API_HOST = "api.kpler.com"
BASIS = f"Port schedule: {SOURCE}"


@dataclass
class KCall:
    vessel: str
    imo: str | None
    mmsi: str | None
    eta: datetime | None
    etd: datetime | None
    terminal: str | None
    berth: str | None
    call_id: str | None


@dataclass
class SyncResult:
    calls: int = 0
    imported: int = 0
    updated: int = 0
    awaiting: int = 0
    skipped: int = 0
    unmatched: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- parsing
def _ts(value: Any) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _attr(attrs: dict, *names: str) -> Any:
    lowered = {k.lower(): v for k, v in attrs.items()}
    for n in names:
        if lowered.get(n.lower()) not in (None, ""):
            return lowered[n.lower()]
    return None


def parse_calls(payload: dict) -> list[KCall]:
    """JSON:API payload -> calls that name a vessel and carry a planned arrival."""
    included: dict[tuple[str, str], dict] = {}
    for item in payload.get("included") or []:
        if isinstance(item, dict) and item.get("id") is not None:
            included[(str(item.get("type")), str(item["id"]))] = item.get("attributes") or {}

    def related(rel: dict, name: str) -> tuple[str, dict]:
        ref = ((rel.get(name) or {}).get("data")) or {}
        if not isinstance(ref, dict) or ref.get("id") is None:
            return "", {}
        rid = str(ref["id"])
        return rid, included.get((str(ref.get("type")), rid), {})

    out: list[KCall] = []
    for c in payload.get("data") or []:
        if not isinstance(c, dict) or c.get("type") != "call":
            continue
        a, rel = c.get("attributes") or {}, c.get("relationships") or {}
        _, v = related(rel, "vessel")
        name = normalize_name(str(_attr(v, "name", "vesselName") or ""))
        imo = str(_attr(v, "imo", "imoNumber") or "").strip()
        mmsi = str(_attr(v, "mmsi") or "").strip()
        if not name and not imo:
            continue  # nothing to match or display
        _, term = related(rel, "terminal")
        _, berth = related(rel, "berth")
        out.append(KCall(vessel=name or f"IMO {imo}", imo=imo if len(imo) == 7 and imo.isdigit() else None,
                         mmsi=mmsi if len(mmsi) == 9 and mmsi.isdigit() else None,
                         eta=_ts((a.get("arrival") or {}).get("timestampUtc")),
                         etd=_ts((a.get("departure") or {}).get("timestampUtc")),
                         terminal=(_attr(term, "name") or None), berth=(_attr(berth, "name") or None),
                         call_id=str(c.get("id")) if c.get("id") else None))
    return out


# ---------------------------------------------------------------- applying
def _match_vessel(db: Session, k: KCall) -> Vessel | None:
    conds = []
    if k.imo:
        conds.append(Vessel.imo == k.imo)
    if k.mmsi:
        conds.append(Vessel.mmsi == k.mmsi)
    if k.vessel and not k.vessel.startswith("IMO "):
        conds.append(Vessel.name_norm == k.vessel)
    if not conds:
        return None
    return db.scalar(select(Vessel).where(or_(*conds), or_(Vessel.is_commercial.is_(True), Vessel.ship_type.is_(None)))
                     .order_by(Vessel.position_at.desc().nulls_last()).limit(1))


def _upsert_call(db: Session, v: Vessel, eta: datetime | None, terminal: str | None, berth: str | None,
                 ref: str | None, now: datetime) -> bool | None:
    """Open or refresh the Colombo call. True = opened, False = refreshed, None = left alone (SLPA owns it)."""
    call = db.scalar(select(PortCall).where(PortCall.vessel_id == v.id, PortCall.status.in_(ACTIVE)))
    if call is not None and call.source == SLPA_SOURCE:
        return None
    if not (v.colombo_bound and (v.colombo_bound_basis or "").startswith("Port schedule")):
        v.colombo_bound, v.colombo_bound_basis = True, BASIS
    is_new = call is None
    if call is None:
        call = PortCall(vessel_id=v.id, status="expected", opened_at=now, updated_at=now, source=SOURCE)
        db.add(call)
    if call.source == SOURCE:
        call.source_reference = ref
        if eta:
            call.eta_reported = eta
    call.terminal_name = terminal or call.terminal_name
    call.berth_code = berth or call.berth_code
    call.updated_at = now
    db.flush()
    return is_new


def apply_calls(db: Session, calls: list[KCall], now: datetime | None = None) -> SyncResult:
    now = now or utcnow()
    res = SyncResult(calls=len(calls))
    seen_vessels: set[int] = set()
    pending: dict[str, KCall] = {}
    for k in calls:
        if k.eta is None or k.eta < now - STALE_ROW:
            res.skipped += 1
            continue
        v = _match_vessel(db, k)
        if v is None:
            res.unmatched.append(k.vessel)
            pending.setdefault(k.vessel, k)   # the first (soonest) call per name wins
            continue
        if v.id in seen_vessels:
            res.skipped += 1
            continue
        seen_vessels.add(v.id)
        opened = _upsert_call(db, v, k.eta, k.terminal, k.berth, k.call_id, now)
        if opened is True:
            res.imported += 1
        elif opened is False:
            res.updated += 1
        else:
            res.skipped += 1
    existing = {s.name_norm: s for s in db.scalars(select(ScheduledCall))}
    for name, k in pending.items():
        s = existing.pop(name, None)
        if s is not None and s.source != SOURCE:
            continue                           # an SLPA entry for the same ship is authoritative
        s = s or ScheduledCall(name_norm=name, vessel_name=name, source=SOURCE, updated_at=now)
        s.eta, s.etb, s.berth_code, s.service, s.source_reference, s.updated_at = k.eta, None, k.berth, None, k.call_id, now
        db.add(s)
        res.awaiting += 1
    for stale in existing.values():
        if stale.source == SOURCE:
            db.delete(stale)
    db.flush()
    return res


def promote_scheduled(db: Session, now: datetime | None = None) -> int:
    """Turn Kpler awaiting entries into tracked calls once AIS reports a ship with the same name. Runs every cycle."""
    now = now or utcnow()
    promoted = 0
    for s in list(db.scalars(select(ScheduledCall).where(ScheduledCall.source == SOURCE))):
        if (s.eta or now) < now - STALE_ROW:
            db.delete(s)
            continue
        v = db.scalar(select(Vessel).where(Vessel.name_norm == s.name_norm,
                                           or_(Vessel.is_commercial.is_(True), Vessel.ship_type.is_(None)))
                      .order_by(Vessel.position_at.desc().nulls_last()).limit(1))
        if v is None:
            continue
        _upsert_call(db, v, s.eta, None, s.berth_code, s.source_reference, now)
        db.delete(s)
        promoted += 1
    db.flush()
    return promoted


# ---------------------------------------------------------------- acquiring the data (budgeted)
def fetch_page(key: str, url: str) -> dict:
    """GET one page. The key is only ever sent to api.kpler.com over https, even when following `links.next`."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.hostname != API_HOST:
        raise ValueError("refusing to send the Kpler API key to another host")
    req = urllib.request.Request(url, headers={"X-Container-API-Key": key, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 - host checked above
        return json.loads(resp.read().decode("utf-8"))


def first_url(unlocode: str) -> str:
    q = urllib.parse.urlencode({"filter[port.unlocode]": unlocode, "filter[status]": "future",
                                "include": "vessels,terminals,berths", "page": 1})
    return f"{BASE_URL}/shipping/calls?{q}"


def _period(now: datetime) -> str:
    return now.strftime("%Y-%m")


def calls_used(db: Session, now: datetime) -> int:
    row = db.get(DataSource, SOURCE)
    return (row.quota_used or 0) if row and row.quota_period == _period(now) else 0


def _spend(db: Session, n: int, now: datetime) -> None:
    row = db.get(DataSource, SOURCE)
    if row is None:
        row = DataSource(name=SOURCE, kind=KIND, status="connecting", records_received=0, records_rejected=0)
        db.add(row)
    if row.quota_period != _period(now):
        row.quota_period, row.quota_used = _period(now), 0
    row.quota_used = (row.quota_used or 0) + n
    db.flush()


def sync(db: Session, *, key: str, unlocode: str, max_pages: int, monthly_budget: int,
         now: datetime | None = None, fetch=fetch_page) -> SyncResult | None:
    """One poll. Every HTTP call is counted first (a failed request can still be billed); returns None when the monthly
    budget is already spent. Raises on HTTP/parse problems (the caller records them)."""
    now = now or utcnow()
    left = monthly_budget - calls_used(db, now)
    if left <= 0:
        record_source(db, SOURCE, KIND, error=f"Monthly call budget spent ({monthly_budget}/{monthly_budget})",
                      status="quota_exhausted", now=now)
        return None
    calls: list[KCall] = []
    url: str | None = first_url(unlocode)
    for _ in range(min(max_pages, left)):
        _spend(db, 1, now)
        db.commit()   # keep the count even if the next step fails
        payload = fetch(key, url)
        calls += parse_calls(payload)
        url = ((payload.get("links") or {}).get("next")) or None
        if not url or not payload.get("data"):
            break
    result = apply_calls(db, calls, now=now)
    record_source(db, SOURCE, KIND, ok=result.imported + result.updated + result.awaiting, rejected=0, now=now, status="connected")
    return result
