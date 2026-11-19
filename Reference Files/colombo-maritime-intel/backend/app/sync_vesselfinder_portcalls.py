"""One-shot, cost-aware sync of VesselFinder Colombo port-call events.

Run on a schedule agreed with the API plan, not once per public page request.
"""
import argparse
import json
from datetime import datetime, timezone

from sqlalchemy import text

from app.config import settings
from app.db import engine
from app.providers import VesselFinderClient


def parse_provider_time(value: str) -> datetime:
    # VesselFinder examples use `YYYY-MM-DD HH:MM:SS UTC`.
    dt = datetime.strptime(value, "%Y-%m-%d %H:%M:%S UTC")
    return dt.replace(tzinfo=timezone.utc)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--interval-minutes", type=int, default=1440)
    args = parser.parse_args()

    if not settings.vesselfinder_api_key:
        raise SystemExit("Set VESSELFINDER_API_KEY in the server environment first.")

    records = VesselFinderClient().colombo_port_calls(args.interval_minutes)
    created = 0
    with engine.begin() as conn:
        port_id = conn.execute(text("SELECT id FROM ports WHERE unlocode='LKCMB'")).scalar_one()
        for event in records:
            event_type = event.get("event")
            if event_type not in {"arrival", "departure"} or not event.get("timestamp"):
                continue
            event_at = parse_provider_time(event["timestamp"])
            imo, mmsi = event.get("imo"), event.get("mmsi")
            vessel = conn.execute(text("""
                SELECT id FROM vessels
                WHERE (:imo IS NOT NULL AND imo=:imo)
                   OR (:mmsi IS NOT NULL AND mmsi=:mmsi)
                ORDER BY id LIMIT 1
            """), {"imo": imo, "mmsi": mmsi}).mappings().first()
            if vessel:
                vessel_id = vessel["id"]
                conn.execute(text("""
                    UPDATE vessels SET
                        name=CASE WHEN :name IS NOT NULL AND :name <> '' THEN :name ELSE name END,
                        vessel_type=CASE WHEN :vessel_type IS NOT NULL AND :vessel_type <> 'Unknown' THEN :vessel_type ELSE vessel_type END,
                        ais_ship_type=COALESCE(:ais_ship_type, ais_ship_type),
                        is_commercial=COALESCE(:is_commercial, is_commercial),
                        updated_at=NOW()
                    WHERE id=:id
                """), {"name": event.get("vessel_name"), "vessel_type": event.get("vessel_type"),
                      "ais_ship_type": event.get("ais_ship_type"), "is_commercial": event.get("is_commercial"),
                      "id": vessel_id})
            else:
                vessel_id = conn.execute(text("""
                    INSERT INTO vessels (imo, mmsi, name, vessel_type, ais_ship_type, is_commercial, source)
                    VALUES (:imo, :mmsi, :name, :vessel_type, :ais_ship_type, :is_commercial, 'VesselFinder PortCalls')
                    RETURNING id
                """), {"imo": imo, "mmsi": mmsi, "name": event.get("vessel_name") or "UNKNOWN VESSEL",
                      "vessel_type": event.get("vessel_type") or "Unknown", "ais_ship_type": event.get("ais_ship_type"),
                      "is_commercial": event.get("is_commercial", False)}).scalar_one()

            normalized_event = "port_arrival" if event_type == "arrival" else "port_departure"
            exists = conn.execute(text("""
                SELECT id FROM port_events
                WHERE vessel_id=:vessel_id AND event_type=:event_type
                  AND event_at=:event_at AND event_source='VesselFinder PortCalls'
                LIMIT 1
            """), {"vessel_id": vessel_id, "event_type": normalized_event, "event_at": event_at}).first()
            if exists:
                continue

            if event_type == "arrival":
                port_call_id = conn.execute(text("""
                    INSERT INTO port_calls (vessel_id, port_id, arrival_actual, status, source, source_reference)
                    VALUES (:vessel_id, :port_id, :event_at, 'arrived', 'VesselFinder PortCalls', :reference)
                    RETURNING id
                """), {"vessel_id": vessel_id, "port_id": port_id, "event_at": event_at, "reference": event.get("port")}).scalar_one()
            else:
                open_call = conn.execute(text("""
                    SELECT id FROM port_calls
                    WHERE vessel_id=:vessel_id AND port_id=:port_id AND departure_actual IS NULL
                    ORDER BY COALESCE(arrival_actual, eta_reported) DESC NULLS LAST LIMIT 1
                """), {"vessel_id": vessel_id, "port_id": port_id}).mappings().first()
                if open_call:
                    port_call_id = open_call["id"]
                    conn.execute(text("""
                        UPDATE port_calls SET departure_actual=:event_at, status='departed',
                            updated_at=NOW(), source='VesselFinder PortCalls'
                        WHERE id=:id
                    """), {"event_at": event_at, "id": port_call_id})
                else:
                    port_call_id = conn.execute(text("""
                        INSERT INTO port_calls (vessel_id, port_id, departure_actual, status, source, source_reference)
                        VALUES (:vessel_id, :port_id, :event_at, 'departed', 'VesselFinder PortCalls', :reference)
                        RETURNING id
                    """), {"vessel_id": vessel_id, "port_id": port_id, "event_at": event_at, "reference": event.get("port")}).scalar_one()

            conn.execute(text("""
                INSERT INTO port_events (port_call_id, vessel_id, port_id, event_type, event_at,
                    event_source, source_reference, raw_event)
                VALUES (:port_call_id, :vessel_id, :port_id, :event_type, :event_at,
                    'VesselFinder PortCalls', :reference, CAST(:raw AS JSONB))
            """), {
                "port_call_id": port_call_id, "vessel_id": vessel_id, "port_id": port_id,
                "event_type": normalized_event, "event_at": event_at,
                "reference": event.get("port"), "raw": json.dumps(event),
            })
            created += 1

        conn.execute(text("""
            UPDATE data_sources SET status='connected', last_success_at=NOW(), last_record_at=NOW(),
                records_received=records_received+:created, last_error=NULL, updated_at=NOW()
            WHERE source_name='VesselFinder'
        """), {"created": created})
    print(f"Received {len(records)} records; inserted {created} new Colombo port events.")


if __name__ == "__main__":
    main()
