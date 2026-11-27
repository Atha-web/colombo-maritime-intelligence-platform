"""Public API response models (versioned under /api/v1). These also drive the OpenAPI docs at /docs."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel

# Trust labels required by the PRD (section 7): every value says where it came from.
LABEL_AIS = "AIS REPORTED"
LABEL_OFFICIAL = "OFFICIAL PORT DATA"
LABEL_INFERRED = "INFERRED FROM AIS"
LABEL_ESTIMATE = "PLATFORM ESTIMATE"


class PositionOut(BaseModel):
    lat: float
    lon: float
    sog: float | None
    cog: float | None
    heading: int | None
    nav_status: int | None
    nav_status_label: str | None
    observed_at: datetime
    received_at: datetime | None
    source: str | None
    age_minutes: float
    stale: bool
    label: str


class VesselBrief(BaseModel):
    imo: str | None
    mmsi: str
    name: str
    category: str
    category_label: str
    destination: str | None
    colombo_bound: bool
    lk_port: str | None = None


class Estimate(BaseModel):
    at: datetime | None
    lower: datetime | None = None
    upper: datetime | None = None
    label: str = LABEL_ESTIMATE
    basis: str | None = None


class TimelineStage(BaseModel):
    key: str
    title: str
    state: str = "upcoming"  # done | current | upcoming | skipped
    actual: datetime | None = None
    actual_label: str | None = None
    predicted: Estimate | None = None
    note: str | None = None


class EventOut(BaseModel):
    event_type: str
    event_at: datetime
    ingested_at: datetime
    source: str
    inferred: bool
    confidence: str
    detail: str | None
    label: str


class PortCallOut(BaseModel):
    eta_ml: Estimate | None = None  # experimental
    eta_ml_note: str | None = None  # why eta_ml is empty
    berth_overdue: bool = False  # past its scheduled berthing with nothing newer to estimate from
    id: int
    status: str
    status_label: str
    vessel: VesselBrief
    position: PositionOut | None = None
    distance_nm: float | None = None
    eta_reported: datetime | None
    eta_reported_label: str | None
    eta: Estimate | None
    arrival_actual: datetime | None
    anchorage_entry_actual: datetime | None
    berth: Estimate | None
    berth_actual: datetime | None
    berth_scheduled: datetime | None = None
    berth_delay_minutes: int | None = None  # actual (or predicted) minus scheduled; > 0 means late
    berth_delay_basis: str | None = None    # "actual" | "predicted"
    departure: Estimate | None
    departure_actual: datetime | None
    port_exit_actual: datetime | None
    terminal_name: str | None
    berth_code: str | None
    source: str | None
    official: bool
    confidence: str | None
    prediction_method: str | None
    updated_at: datetime
    timeline: list[TimelineStage] | None = None
    events: list[EventOut] | None = None


class VesselSummary(VesselBrief):
    position: PositionOut | None
    call_status: str | None


class VesselDetail(VesselSummary):
    callsign: str | None
    ship_type: int | None
    length_m: float | None
    beam_m: float | None
    draught_m: float | None
    reported_eta: datetime | None
    colombo_bound_basis: str | None
    first_seen_at: datetime
    port_call: PortCallOut | None
    eta: dict[str, Any] | None
    labels: dict[str, str]


class SearchResponse(BaseModel):
    query: str
    kind: str  # imo | mmsi | name
    note: str | None = None
    count: int
    results: list[VesselSummary]
    scheduled: list[dict] = []  # name matches on a berthing schedule with no tracked ship yet; not counted above


class MapVessel(BaseModel):
    imo: str | None
    mmsi: str
    name: str
    category: str
    lat: float
    lon: float
    sog: float | None
    cog: float | None
    heading: int | None
    destination: str | None
    observed_at: datetime
    stale: bool
    colombo_bound: bool
    lk_port: str | None = None
    call_status: str | None


class MapResponse(BaseModel):
    generated_at: datetime
    count: int
    vessels: list[MapVessel]


class Summary(BaseModel):
    port: str
    unlocode: str
    generated_at: datetime
    expected_arrivals: int
    at_anchorage: int
    at_berth: int
    departing_next_24h: int
    departed_24h: int
    tracked_vessels: int
    latest_position_at: datetime | None
    feed_mode: str
    window_note: str


class CallsResponse(BaseModel):
    generated_at: datetime
    count: int
    calls: list[PortCallOut]
