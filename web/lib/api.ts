import type {
  Accuracy, Analytics, BerthMonitor, CallsResponse, ScheduledResponse, ModelStatus, Geofences, MapResponse, Meta, SearchResponse, Source, Summary, TrackResponse, VesselDetail,
} from "./types";

/**
 * Browser-visible API origin. Only a *public* URL belongs here: provider API keys live on the server.
 * An empty string means "same origin" (used behind the nginx reverse proxy).
 */
export const API_BASE = (process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000").replace(/\/$/, "");

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function get<T>(path: string, signal?: AbortSignal): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}`, { signal, headers: { Accept: "application/json" } });
  } catch (e) {
    if ((e as Error).name === "AbortError") throw e;
    throw new ApiError(0, "Cannot reach the tracking service. Check your connection and try again.");
  }
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      if (typeof body.detail === "string") detail = body.detail;
    } catch {
      /* non-JSON error body */
    }
    if (res.status === 429) detail = "Too many requests. Please wait a moment and try again.";
    throw new ApiError(res.status, detail);
  }
  return (await res.json()) as T;
}

export function wsUrl(): string {
  if (API_BASE) return `${API_BASE.replace(/^http/, "ws")}/ws/v1/vessels`;
  const proto = window.location.protocol === "https:" ? "wss" : "ws";
  return `${proto}://${window.location.host}/ws/v1/vessels`;
}

const P = "/api/v1/port/colombo";
export const api = {
  meta: (s?: AbortSignal) => get<Meta>("/api/v1/meta", s),
  summary: (s?: AbortSignal) => get<Summary>(`${P}/summary`, s),
  map: (s?: AbortSignal) => get<MapResponse>(`${P}/map`, s),
  arrivals: (s?: AbortSignal) => get<CallsResponse>(`${P}/arrivals`, s),
  anchorage: (s?: AbortSignal) => get<CallsResponse>(`${P}/anchorage`, s),
  berths: (s?: AbortSignal) => get<CallsResponse>(`${P}/berths`, s),
  departures: (s?: AbortSignal) => get<CallsResponse>(`${P}/departures`, s),
  schedule: (params: { status?: string; category?: string }, s?: AbortSignal) => {
    const q = new URLSearchParams();
    if (params.status) q.set("status", params.status);
    if (params.category) q.set("category", params.category);
    return get<CallsResponse>(`${P}/schedule?${q}`, s);
  },
  model: (s?: AbortSignal) => get<ModelStatus>("/api/v1/model", s),
  geofences: (s?: AbortSignal) => get<Geofences>(`${P}/geofences`, s),
  scheduled: (s?: AbortSignal) => get<ScheduledResponse>(`${P}/scheduled`, s),
  berthMonitor: (s?: AbortSignal) => get<BerthMonitor>(`${P}/berth-monitor`, s),
  analytics: (days = 7, s?: AbortSignal) => get<Analytics>(`${P}/analytics?days=${days}`, s),
  accuracy: (s?: AbortSignal) => get<Accuracy>(`${P}/accuracy`, s),
  sources: (s?: AbortSignal) => get<{ generated_at: string; sources: Source[] }>("/api/v1/sources", s),
  search: (q: string, s?: AbortSignal) => get<SearchResponse>(`/api/v1/search?q=${encodeURIComponent(q)}`, s),
  vessel: (id: string, s?: AbortSignal) => get<VesselDetail>(`/api/v1/vessels/${encodeURIComponent(id)}`, s),
  track: (id: string, hours = 72, s?: AbortSignal) =>
    get<TrackResponse>(`/api/v1/vessels/${encodeURIComponent(id)}/track?hours=${hours}`, s),
};
