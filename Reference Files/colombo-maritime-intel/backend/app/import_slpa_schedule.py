"""Import a permissioned SLPA/terminal schedule CSV (not a web scraper).

CSV columns: vessel_name, imo, mmsi, eta, terminal, berth, source_reference
Timestamps must be ISO-8601 and include a timezone offset. Use Asia/Colombo time
(e.g. 2026-11-19T08:30:00+05:30) for SLPA schedules.
"""
import argparse
import csv
from datetime import datetime
from pathlib import Path

from sqlalchemy import text

from app.db import engine


def parse_dt(value: str | None):
    if not value:
        return None
    dt = datetime.fromisoformat(value.strip())
    if dt.tzinfo is None:
        raise ValueError(f"Timestamp must include timezone offset: {value}")
    return dt


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("csv_file", type=Path)
    parser.add_argument("--source", default="SLPA permissioned schedule import")
    args = parser.parse_args()

    with args.csv_file.open(newline="", encoding="utf-8-sig") as handle:
        rows = list(csv.DictReader(handle))

    with engine.begin() as conn:
        port_id = conn.execute(text("SELECT id FROM ports WHERE unlocode='LKCMB'")).scalar_one()
        for row in rows:
            name = (row.get("vessel_name") or "").strip()
            if not name:
                continue
            vessel = conn.execute(text("""
                SELECT id FROM vessels
                WHERE (:imo IS NOT NULL AND imo=:imo)
                   OR (:mmsi IS NOT NULL AND mmsi=:mmsi)
                   OR (LOWER(name)=LOWER(:name))
                ORDER BY id LIMIT 1
            """), {"imo": (row.get("imo") or None), "mmsi": (row.get("mmsi") or None), "name": name}).mappings().first()
            if vessel:
                vessel_id = vessel["id"]
            else:
                vessel_id = conn.execute(text("""
                    INSERT INTO vessels (imo, mmsi, name, vessel_type, is_commercial, source)
                    VALUES (:imo, :mmsi, :name, 'Unknown', TRUE, :source) RETURNING id
                """), {"imo": row.get("imo") or None, "mmsi": row.get("mmsi") or None, "name": name, "source": args.source}).scalar_one()
            eta = parse_dt(row.get("eta"))
            conn.execute(text("""
                INSERT INTO port_calls (vessel_id, port_id, eta_reported, terminal_name, status, source, source_reference)
                VALUES (:vessel_id, :port_id, :eta, :terminal, 'expected', :source, :source_reference)
            """), {
                "vessel_id": vessel_id, "port_id": port_id, "eta": eta,
                "terminal": row.get("terminal") or None, "source": args.source,
                "source_reference": row.get("source_reference") or row.get("berth") or None,
            })
    print(f"Imported {len(rows)} schedule rows from {args.csv_file}")


if __name__ == "__main__":
    main()
