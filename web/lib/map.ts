// Map data helpers. MapLibre and GeoJSON use [lon, lat]; the API uses [lat, lon].
import { STATUS_COLORS, TRANSIT_COLOR } from "./format";
import type { MapVessel } from "./types";

export type LngLat = [number, number];
export type MapViewName = "colombo" | "inbound" | "world";

export const COLOMBO: LngLat = [79.8478, 6.9514];

/** Plain sea-blue background with no outside requests, used when the map style cannot be loaded. */
export const FALLBACK_STYLE = {
  version: 8 as const, sources: {},
  layers: [{ id: "plain", type: "background" as const, paint: { "background-color": "#aadaf0" } }],
};

type StyleTarget = {
  once: (event: "styledata", handler: () => void) => unknown;
  on: (event: "error", handler: () => void) => unknown;
  setStyle: (style: typeof FALLBACK_STYLE, options: { diff: boolean }) => unknown;
};

/** Switch to the plain style if the real one errors or does not arrive in time. Returns a cleanup function. */
export function fallBackIfStyleFails(map: StyleTarget, onFallback: () => void, timeoutMs = 10000): () => void {
  let settled = false;
  const fall = () => {
    if (settled) return;
    settled = true;
    clearTimeout(timer);
    map.setStyle(FALLBACK_STYLE, { diff: false });
    onFallback();
  };
  const timer = setTimeout(fall, timeoutMs);
  map.once("styledata", () => { settled = true; clearTimeout(timer); });
  map.on("error", fall);  // only matters before the style arrives; later tile errors are ignored
  return () => clearTimeout(timer);
}

export const isColomboShip = (v: MapVessel): boolean => v.colombo_bound || Boolean(v.call_status);

/** Ships the "Inbound" view frames: those with a Colombo call, or heading for Colombo. */
export const inboundShips = (vessels: MapVessel[]): MapVessel[] =>
  vessels.filter((v) => v.call_status ? ["expected", "approaching"].includes(v.call_status) : v.colombo_bound);

/** South-west and north-east corners around the points, or null when there are none. */
export function boundsOf(points: LngLat[]): [LngLat, LngLat] | null {
  if (!points.length) return null;
  const lons = points.map((p) => p[0]), lats = points.map((p) => p[1]);
  return [[Math.min(...lons), Math.min(...lats)], [Math.max(...lons), Math.max(...lats)]];
}

export const iconName = (color: string, stationary: boolean): string => `${stationary ? "dot" : "arrow"}-${color}`;

export function vesselFeatures(vessels: MapVessel[], selected?: string | null): GeoJSON.FeatureCollection<GeoJSON.Point> {
  return {
    type: "FeatureCollection",
    features: vessels.map((v) => ({
      type: "Feature",
      geometry: { type: "Point", coordinates: [v.lon, v.lat] },
      properties: {
        mmsi: v.mmsi,
        icon: iconName((v.call_status && STATUS_COLORS[v.call_status]) || TRANSIT_COLOR, (v.sog ?? 0) < 0.5),
        rotation: (v.sog ?? 0) < 0.5 ? 0 : v.heading ?? v.cog ?? 0,
        opacity: v.stale ? 0.45 : 1,
        selected: v.mmsi === selected,
        // Higher draws on top: the selected ship, then Colombo ships, then other traffic.
        order: v.mmsi === selected ? 2 : isColomboShip(v) ? 1 : 0,
      },
    })),
  };
}

/** A circle of the given radius as a polygon ring. Good enough at port scale, away from the poles. */
export function circleRing([lon, lat]: LngLat, radiusNm: number, steps = 72): LngLat[] {
  const dLat = radiusNm / 60;
  const dLon = dLat / Math.cos((lat * Math.PI) / 180);
  const ring = Array.from({ length: steps }, (_, i): LngLat => {
    const a = (i / steps) * 2 * Math.PI;
    return [lon + dLon * Math.cos(a), lat + dLat * Math.sin(a)];
  });
  return [...ring, ring[0]];
}
