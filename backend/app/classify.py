"""Vessel identity validation, AIS ship-type classification and Colombo-destination detection."""
from __future__ import annotations

import re

# ITU-R M.1371 navigational status codes.
NAV_STATUS = {
    0: "Under way using engine", 1: "At anchor", 2: "Not under command", 3: "Restricted manoeuvrability",
    4: "Constrained by draught", 5: "Moored", 6: "Aground", 7: "Engaged in fishing",
    8: "Under way sailing", 11: "Power-driven vessel towing astern", 12: "Power-driven vessel pushing ahead",
    14: "AIS-SART / MOB / EPIRB active", 15: "Not defined",
}


def nav_status_label(code: int | None) -> str | None:
    return None if code is None else NAV_STATUS.get(code, f"Status {code}")


def classify_ship_type(code: int | None) -> tuple[str, bool]:
    """Return (category, is_commercial).

    Only cargo, tanker, passenger and 'other commercial' types (60-99) are treated as commercial.
    Unknown/unclassified codes are never assumed to be commercial (PRD FR-006). The starter
    project wrongly counted 35 (military), 36 (sailing) and 37 (pleasure craft) as commercial.
    """
    if code is None:
        return "unknown", False
    if 60 <= code <= 69:
        return "passenger", True
    if 70 <= code <= 79:
        return "cargo", True
    if 80 <= code <= 89:
        return "tanker", True
    if 90 <= code <= 99:
        return "other", True
    return "unknown", False


def category_label(category: str) -> str:
    return {"cargo": "Cargo vessel", "tanker": "Tanker", "passenger": "Passenger vessel",
            "other": "Other commercial vessel"}.get(category, "Unclassified")


def is_valid_imo(value: str) -> bool:
    """IMO numbers are 7 digits; the last digit is a weighted checksum of the first six."""
    if not re.fullmatch(r"\d{7}", value or ""):
        return False
    digits = [int(c) for c in value]
    return sum(d * w for d, w in zip(digits[:6], range(7, 1, -1))) % 10 == digits[6]


def is_valid_mmsi(value: str) -> bool:
    """Ship-station MMSI: 9 digits whose first three digits are a Maritime Identification Digit (2xx-7xx)."""
    return bool(re.fullmatch(r"[2-7]\d{8}", value or ""))


def normalize_name(name: str | None) -> str:
    return re.sub(r"\s+", " ", (name or "").replace("@", " ")).strip().upper()


_COLOMBO = re.compile(r"(?<![A-Z])(COLOMBO|LK\s?CMB|CMB)(?![A-Z])")
_SEPARATORS = re.compile(r"\s*(?:>+|=>|->|-{1,2}|\bTO\b)\s*")


def parse_colombo_destination(destination: str | None) -> tuple[bool, str | None]:
    """Decide whether a free-text AIS destination points at Colombo.

    Returns (is_bound, basis). The result is an *unverified report* (PRD FR-016); a text such as
    "SINGAPORE>COLOMBO" is bound, whereas "COLOMBO>SINGAPORE" (departing) is not.
    """
    text = normalize_name(destination)
    if not text:
        return False, None

    segments = [s for s in _SEPARATORS.split(text) if s]
    final = segments[-1] if segments else text
    if _COLOMBO.search(final):
        return True, f'AIS destination text "{text}" (unverified)'
    return False, None


# Sri Lankan ports as they appear in free-text AIS destinations (names or UN/LOCODE). Galle is mostly a waiting point
# ("GALLE FOR ORDERS"), not a berth, but the ship is still heading for Sri Lankan waters.
_SL_PORTS = {
    "Colombo": r"COLOMBO",
    "Galle": r"GALLE",
    "Hambantota": r"HAMBANTOTA",
    "Trincomalee": r"TRINCOMALEE|TRINCO",
    "Kankesanthurai": r"KANKESANTHURAI|KANKESANTURAI",
    "Jaffna": r"JAFFNA",
}
_SL_CODE = re.compile(r"(?<![A-Z])(?:LK|SL|CEY)\s?([A-Z]{3})(?![A-Z])")
_SL_NAMED = {name: re.compile(r"(?<![A-Z])(?:" + pat + r")(?![A-Z])") for name, pat in _SL_PORTS.items()}
_SL_CODES = {"CMB": "Colombo", "GAL": "Galle", "HBA": "Hambantota", "TRR": "Trincomalee", "KKS": "Kankesanthurai", "JAF": "Jaffna"}
_SL_GENERIC = re.compile(r"(?<![A-Z])(SRI ?LANKA|CEYLON)(?![A-Z])")


def parse_srilanka_destination(destination: str | None) -> str | None:
    """Return the Sri Lankan port a free-text destination points at ('Colombo', 'Galle', ...), 'Sri Lanka' for a
    country-only text, or None. Only the final leg counts: 'LKCMB > GHTEM' is a ship leaving Colombo."""
    text = normalize_name(destination)
    if not text:
        return None
    segments = [s for s in _SEPARATORS.split(text) if s]
    final = segments[-1] if segments else text
    m = _SL_CODE.search(final)
    if m and m.group(1) in _SL_CODES:
        return _SL_CODES[m.group(1)]
    for name, rx in _SL_NAMED.items():
        if name == "Colombo":
            continue
        if rx.search(final):
            return name
    if _COLOMBO.search(final):
        return "Colombo"
    if _SL_GENERIC.search(final):
        return "Sri Lanka"
    return None
