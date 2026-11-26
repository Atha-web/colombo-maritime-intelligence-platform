// Mirrors backend/app/schemas.py. Keep in sync with the OpenAPI document at /docs.

export type Position = {
  lat: number;
  lon: number;
  sog: number | null;
  cog: number | null;
  heading: number | null;
  nav_status: number | null;
  nav_status_label: string | null;
  observed_at: string;
  received_at: string | null;
  source: string | null;
  age_minutes: number;
  stale: boolean;
  label: string;
};

export type VesselBrief = {
  imo: string | null;
  mmsi: string;
  name: string;
  category: string;
  category_label: string;
  destination: string | null;
  colombo_bound: boolean;
  lk_port?: string | null;
};

export type VesselSummary = VesselBrief & { position: Position | null; call_status: string | null };

export type Estimate = { at: string | null; lower: string | null; upper: string | null; label: string; basis: string | null };

export type TimelineStage = {
  key: string;
  title: string;
  state: "done" | "current" | "upcoming" | "skipped";
  actual: string | null;
  actual_label: string | null;
  predicted: Estimate | null;
  note: string | null;
};

export type PortEvent = {
  event_type: string;
  event_at: string;
  ingested_at: string;
  source: string;
  inferred: boolean;
  confidence: string;
  detail: string | null;
  label: string;
};

export type PortCall = {
  id: number;
  status: string;
  status_label: string;
  vessel: VesselBrief;
  position: Position | null;
  distance_nm: number | null;
  eta_reported: string | null;
  eta_reported_label: string | null;
  eta: Estimate | null;
  arrival_actual: string | null;
  anchorage_entry_actual: string | null;
  berth: Estimate | null;
  berth_actual: string | null;
  berth_scheduled: string | null;
  berth_delay_minutes: number | null;
  berth_delay_basis: "actual" | "predicted" | null;
  departure: Estimate | null;
  departure_actual: string | null;
  port_exit_actual: string | null;
  terminal_name: string | null;
  berth_code: string | null;
  source: string | null;
  official: boolean;
  confidence: string | null;
  prediction_method: string | null;
  updated_at: string;
  timeline: TimelineStage[] | null;
  events: PortEvent[] | null;
};

export type EtaResult = {
  available: boolean;
  reason: string | null;
  method: string;
  generated_at: string | null;
  position_at: string | null;
  stale: boolean;
  distance_nm: number | null;
  speed_kn_used: number | null;
  speed_samples: number;
  eta: string | null;
  lower: string | null;
  upper: string | null;
  confidence: string | null;
  label: string;
  disclaimer: string;
};

export type VesselDetail = VesselSummary & {
  callsign: string | null;
  ship_type: number | null;
  length_m: number | null;
  beam_m: number | null;
  draught_m: number | null;
  reported_eta: string | null;
  colombo_bound_basis: string | null;
  first_seen_at: string;
  port_call: PortCall | null;
  eta: EtaResult | { available: false; reason: string; label: string } | null;
  labels: Record<string, string>;
};

export type SearchResponse = { query: string; kind: string; note: string | null; count: number; results: VesselSummary[] };

export type MapVessel = {
  imo: string | null;
  mmsi: string;
  name: string;
  category: string;
  lat: number;
  lon: number;
  sog: number | null;
  cog: number | null;
  heading: number | null;
  destination: string | null;
  observed_at: string;
  stale: boolean;
  colombo_bound: boolean;
  lk_port?: string | null;
  call_status: string | null;
};

export type MapResponse = { generated_at: string; count: number; vessels: MapVessel[] };

export type Summary = {
  port: string;
  unlocode: string;
  generated_at: string;
  expected_arrivals: number;
  at_anchorage: number;
  at_berth: number;
  departing_next_24h: number;
  departed_24h: number;
  tracked_vessels: number;
  latest_position_at: string | null;
  feed_mode: string;
  window_note: string;
};

export type CallsResponse = { generated_at: string; count: number; calls: PortCall[] };

export type Meta = {
  name: string;
  version: string;
  feed_mode: string;
  feed_description: string;
  feed_warning: string | null;
  port: { name: string; unlocode: string; lat: number; lon: number; approach_radius_nm: number };
  stale_after_minutes: number;
  labels: Record<string, string>;
  disclaimer: string;
};

export type Source = {
  name: string;
  kind: string;
  status: string;
  last_success_at: string | null;
  last_record_at: string | null;
  records_received: number;
  records_rejected: number;
  reject_reasons: Record<string, number>;
  recent_error: boolean;
};

export type TrackPoint = { lat: number; lon: number; sog: number | null; cog: number | null; observed_at: string };
export type TrackResponse = { points: TrackPoint[]; count: number; hours: number; label: string; note: string };

export type Geofences = {
  reference_point: { lat: number; lon: number };
  approach_radius_nm: number;
  zones: { name: string; type: string; polygon: [number, number][]; approximate: boolean }[];
  warning: string;
};

export type AccuracyRow = { horizon: string; samples: number; mae_hours: number; bias_hours: number };
export type Accuracy = { calls_evaluated: number; kinds: Record<string, AccuracyRow[]>; note: string };
export type ModelStatus = {
  deployed: boolean;
  method: string;
  completed_calls: number;
  required_calls?: number;
  reason?: string;
  version?: string;
  trained_at?: string;
  calls?: number;
  samples?: number;
  metrics?: { holdout_samples: number; mae_baseline_h: number; mae_model_h: number; improvement: number; interval_coverage: number };
};

// ---- Berth monitor and analytics (backend/app/routers/insights.py) ----
export type Envelope = { as_of: string; data_age_seconds: number | null; sources: string[] };
export type BerthMonitor = Envelope & {
  alongside: number;
  at_anchorage: number;
  terminals: { name: string; count: number; vessels: PortCall[]; listed: ScheduledShip[] }[];
  anchorage: PortCall[];
  upcoming: PortCall[];
  awaiting_ais: ScheduledShip[];
  note: string;
};
export type DurationStat = { samples: number; median_hours: number | null };
export type Analytics = Envelope & {
  period_days: number;
  status_counts: Record<string, number>;
  daily: { date: string; arrivals: number; departures: number }[];
  durations: { category: string; wait: DurationStat; stay: DurationStat }[];
  schedule_delay: DurationStat;
  accuracy: Accuracy;
  limitations: string;
};

export type ScheduledShip = {
  name: string;
  eta: string | null;
  scheduled_berth: string | null;
  berth_code: string | null;
  terminal_name: string | null;
  service: string | null;
  reference: string | null;
  source: string;
  status: "awaiting_ais";
  label: string;
};
export type ScheduledResponse = Envelope & { count: number; ships: ScheduledShip[]; note: string };
