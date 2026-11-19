"""Authorised port-schedule CSV import (PRD FR-038).

Only import data you are permitted to use. Public web pages are not a licence to scrape or redistribute.

Required columns: vessel_name, imo, mmsi, eta, terminal, berth, source_reference
  * eta must be ISO-8601 *with a timezone offset* (e.g. 2026-11-20T06:30:00+05:30)
  * a row must identify the vessel by a valid IMO and/or MMSI; unknown vessels also need a valid MMSI
Optional column: berth_time (scheduled berthing time, same ISO-8601 rule). It is stored as the official
scheduled berth time and compared with the AIS-inferred actual berthing to report the delay.
Rows that fail validation are rejected and reported; valid rows still import.
"""
from __future__ import annotations

import csv
import io
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.classify import is_valid_imo, is_valid_mmsi, normalize_name
from app.models import PortCall, Vessel
from app.services.ingest import record_source, utcnow
from app.services.lifecycle import ACTIVE

SOURCE = "SLPA schedule import"
REQUIRED = ["vessel_name", "imo", "mmsi", "eta", "terminal", "berth", "source_reference"]


@dataclass
class ImportResult:
    imported: int = 0
    updated: int = 0
    rejected: list[dict] = field(default_factory=list)


def _parse_eta(text: str) -> datetime:
    dt = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("eta must include a timezone offset, e.g. +05:30")
    return dt.astimezone(timezone.utc)


def import_schedule(db: Session, fileobj, label: str = SOURCE, now: datetime | None = None) -> ImportResult:
    now = now or utcnow()
    reader = csv.DictReader(fileobj)
    missing = [c for c in REQUIRED if c not in (reader.fieldnames or [])]
    if missing:
        raise ValueError(f"CSV is missing required columns: {', '.join(missing)}")
    result = ImportResult()
    for line, row in enumerate(reader, start=2):
        try:
            imo, mmsi = (row["imo"] or "").strip(), (row["mmsi"] or "").strip()
            name = normalize_name(row["vessel_name"])
            if not name:
                raise ValueError("vessel_name is empty")
            if not imo and not mmsi:
                raise ValueError("IMO or MMSI is required")
            if imo and not is_valid_imo(imo):
                raise ValueError(f"invalid IMO number {imo!r}")
            if mmsi and not is_valid_mmsi(mmsi):
                raise ValueError(f"invalid MMSI {mmsi!r}")
            eta = _parse_eta(row["eta"])
            berth_text = (row.get("berth_time") or "").strip()
            berth_sched = _parse_eta(berth_text) if berth_text else None
            vessel = None
            if imo:
                vessel = db.scalar(select(Vessel).where(Vessel.imo == imo))
            if vessel is None and mmsi:
                vessel = db.scalar(select(Vessel).where(Vessel.mmsi == mmsi))
            if vessel is None:
                if not mmsi:
                    raise ValueError("unknown vessel: an MMSI is required to create it")
                vessel = Vessel(mmsi=mmsi, imo=imo or None, name=name, name_norm=name, category="unknown",
                                is_commercial=True, created_at=now, updated_at=now)
                db.add(vessel)
                db.flush()
            elif imo and not vessel.imo:
                vessel.imo = imo
            reference = (row["source_reference"] or "").strip() or None
            vessel.colombo_bound = True
            vessel.colombo_bound_basis = f"Port schedule: {reference or label}"
            call = db.scalar(select(PortCall).where(PortCall.vessel_id == vessel.id, PortCall.status.in_(ACTIVE)))
            if call is None:
                call = PortCall(vessel_id=vessel.id, status="expected", opened_at=now, updated_at=now)
                db.add(call)
                result.imported += 1
            else:
                result.updated += 1
            call.eta_reported, call.official, call.source, call.source_reference = eta, True, label, reference
            if berth_sched is not None:
                call.berth_time_scheduled = berth_sched
            call.terminal_name = (row["terminal"] or "").strip() or call.terminal_name
            call.berth_code = (row["berth"] or "").strip() or call.berth_code
            call.updated_at = now
            db.flush()  # sessions run with autoflush off; later rows for the same vessel must see this call
        except (ValueError, KeyError) as exc:
            result.rejected.append({"line": line, "vessel_name": row.get("vessel_name"), "reason": str(exc)})
    record_source(db, SOURCE, "port_schedule", ok=result.imported + result.updated, rejected=len(result.rejected), now=now)
    return result


def main(argv: list[str] | None = None) -> int:
    import argparse

    from app.db import init_db, session_scope

    p = argparse.ArgumentParser(description="Import an authorised Colombo berthing-schedule CSV")
    p.add_argument("csv_path")
    p.add_argument("--source", default=SOURCE, help="Label stored as the data source")
    args = p.parse_args(argv)
    init_db()
    with open(args.csv_path, newline="", encoding="utf-8-sig") as fh, session_scope() as db:
        res = import_schedule(db, io.StringIO(fh.read()), label=args.source)
    print(f"imported={res.imported} updated={res.updated} rejected={len(res.rejected)}")
    for r in res.rejected:
        print(f"  line {r['line']}: {r['reason']} ({r['vessel_name']})", file=sys.stderr)
    return 0 if not res.rejected else 2


if __name__ == "__main__":
    raise SystemExit(main())
