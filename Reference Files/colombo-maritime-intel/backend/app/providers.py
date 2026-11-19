"""External provider adapters. All provider credentials stay on the server."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
import httpx

from app.config import settings

VESSELFINDER_BASE = "https://api.vesselfinder.com"
MARINETRAFFIC_BASE = "https://services.marinetraffic.com/api"


class ProviderError(RuntimeError):
    pass


def _safe_float(value: Any) -> float | None:
    try:
        if value in (None, "", "N/A"):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def is_commercial_vessel(vessel_type: Any, ais_type: Any = None) -> bool:
    try:
        code = int(ais_type) if ais_type not in (None, "") else int(vessel_type)
        if 60 <= code <= 99 or 30 <= code <= 33 or 35 <= code <= 39:
            return True
    except (TypeError, ValueError):
        pass
    label = str(vessel_type or "").lower()
    if any(word in label for word in ("pleasure", "yacht", "recreational", "sailing", "leisure")):
        return False
    return any(word in label for word in (
        "cargo", "container", "bulk", "tanker", "gas carrier", "lng", "lpg",
        "passenger", "ferry", "ro-ro", "roro", "vehicle carrier", "offshore",
        "supply", "tug", "tow", "dredger", "bunker", "reefer", "chemical",
        "oil", "livestock", "heavy lift", "fishing"
    ))


def vessel_type_label(raw_type: Any, fallback: Any = None) -> str:
    try:
        code = int(raw_type)
        if 60 <= code <= 69: return "Passenger vessel"
        if 70 <= code <= 79: return "Cargo vessel"
        if 80 <= code <= 89: return "Tanker"
        if 90 <= code <= 99: return "Other commercial vessel"
        if 30 <= code <= 39: return "Fishing vessel"
    except (TypeError, ValueError):
        pass
    return str(fallback or raw_type or "Unknown")


def normalize_vesselfinder_record(record: dict[str, Any]) -> dict[str, Any] | None:
    ais = record.get("AIS") or {}
    master = record.get("MASTER") or record.get("Master") or {}
    voyage = record.get("VOYAGE") or record.get("Voyage") or {}
    if not ais and not master:
        return None

    imo_raw = ais.get("IMO") or master.get("IMO")
    mmsi_raw = ais.get("MMSI")
    timestamp = ais.get("TIMESTAMP")
    observed_at = None
    if timestamp:
        try:
            observed_at = datetime.strptime(timestamp, "%Y-%m-%d %H:%M:%S UTC").replace(tzinfo=timezone.utc)
        except ValueError:
            observed_at = None

    ais_type = ais.get("TYPE") or master.get("TYPE")
    vessel_type = vessel_type_label(ais_type, ais.get("TYPE_NAME") or master.get("TYPE_NAME"))
    return {
        "name": (ais.get("NAME") or master.get("NAME") or "").strip() or None,
        "imo": str(imo_raw) if imo_raw and str(imo_raw) != "0" else None,
        "mmsi": str(mmsi_raw) if mmsi_raw else None,
        "callsign": ais.get("CALLSIGN") or master.get("CALLSIGN"),
        "vessel_type": vessel_type,
        "ais_ship_type": ais_type,
        "is_commercial": is_commercial_vessel(vessel_type, ais_type),
        "flag": ais.get("FLAG") or master.get("FLAG"),
        "latitude": _safe_float(ais.get("LATITUDE")),
        "longitude": _safe_float(ais.get("LONGITUDE")),
        "speed_knots": _safe_float(ais.get("SPEED")),
        "course": _safe_float(ais.get("COURSE")),
        "heading": _safe_float(ais.get("HEADING")),
        "destination": ais.get("DESTINATION"),
        "reported_eta": ais.get("ETA_AIS") or ais.get("ETA"),
        "draught_m": _safe_float(ais.get("DRAUGHT")),
        "observed_at": observed_at,
        "last_port": voyage.get("LAST_PORT") or voyage.get("PORT"),
        "source": "VesselFinder",
    }


class VesselFinderClient:
    """Credit-based API adapter for vessel lookup and Colombo port-call data."""

    def __init__(self) -> None:
        if not settings.vesselfinder_api_key:
            raise ProviderError("VESSELFINDER_API_KEY is not configured")
        self.client = httpx.Client(timeout=25.0)

    def vessel_lookup(self, identifier: str) -> list[dict[str, Any]]:
        key = "imo" if identifier.isdigit() and len(identifier) == 7 else "mmsi"
        response = self.client.get(
            f"{VESSELFINDER_BASE}/vessels",
            params={
                "userkey": settings.vesselfinder_api_key,
                key: identifier,
                "format": "json",
                "extradata": "voyage,master",
            },
        )
        response.raise_for_status()
        payload = response.json()
        if isinstance(payload, dict) and payload.get("error"):
            raise ProviderError(str(payload["error"]))
        return [row for row in (normalize_vesselfinder_record(x) for x in payload) if row]

    def colombo_port_calls(self, interval_minutes: int = 1440) -> list[dict[str, Any]]:
        response = self.client.get(
            f"{VESSELFINDER_BASE}/portcalls",
            params={
                "userkey": settings.vesselfinder_api_key,
                "interval": interval_minutes,
                "locode": settings.vesselfinder_port_locode,
                "format": "json",
                "extradata": "ais,voyage",
            },
        )
        response.raise_for_status()
        payload = response.json()
        if isinstance(payload, dict) and payload.get("error"):
            raise ProviderError(str(payload["error"]))
        result = []
        for row in payload:
            pc = row.get("PORTCALL") or {}
            ais = row.get("AIS") or {}
            result.append({
                "event": (pc.get("EVENT") or "").lower(),
                "timestamp": pc.get("TIMESTAMP"),
                "port": pc.get("PORT"),
                "imo": str(pc.get("IMO") or ais.get("IMO") or "") or None,
                "mmsi": str(pc.get("MMSI") or ais.get("MMSI") or "") or None,
                "vessel_name": ais.get("NAME"),
                "vessel_type": vessel_type_label(ais.get("TYPE"), ais.get("TYPE_NAME")),
                "ais_ship_type": ais.get("TYPE"),
                "is_commercial": is_commercial_vessel(ais.get("TYPE_NAME") or ais.get("TYPE"), ais.get("TYPE")),
                "source": "VesselFinder PortCalls",
            })
        return result


class MarineTrafficClient:
    """Name/identifier search provider. Confirm endpoint entitlement and limits with the contract."""

    def __init__(self) -> None:
        if not settings.marinetraffic_api_key:
            raise ProviderError("MARINETRAFFIC_API_KEY is not configured")
        self.client = httpx.Client(timeout=25.0)

    def search(self, query: str) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"protocol": "json"}
        if query.isdigit() and len(query) == 7:
            params["imo"] = query
        elif query.isdigit():
            params["mmsi"] = query
        else:
            params["shipname"] = query
        response = self.client.get(
            f"{MARINETRAFFIC_BASE}/shipsearch/{settings.marinetraffic_api_key}",
            params=params,
        )
        response.raise_for_status()
        payload = response.json()
        if isinstance(payload, dict) and payload.get("ERROR"):
            raise ProviderError(str(payload["ERROR"]))
        normalized = []
        for row in payload if isinstance(payload, list) else []:
            normalized.append({
                "name": (row.get("SHIPNAME") or "").strip() or None,
                "imo": str(row.get("IMO")) if row.get("IMO") not in (None, "", "0") else None,
                "mmsi": str(row.get("MMSI")) if row.get("MMSI") else None,
                "callsign": row.get("CALLSIGN"),
                "vessel_type": row.get("TYPE_NAME") or "Unknown",
                "ais_ship_type": None,
                "is_commercial": is_commercial_vessel(row.get("TYPE_NAME")),
                "flag": row.get("FLAG"),
                "latitude": None,
                "longitude": None,
                "speed_knots": None,
                "course": None,
                "heading": None,
                "destination": None,
                "reported_eta": None,
                "observed_at": None,
                "source": "MarineTraffic Search",
            })
        return normalized
