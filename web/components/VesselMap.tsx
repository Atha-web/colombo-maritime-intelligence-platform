"use client";

import L from "leaflet";
import "leaflet/dist/leaflet.css";
import Link from "next/link";
import { useEffect, useMemo, useRef, useState } from "react";
import { Circle, CircleMarker, MapContainer, Marker, Polygon, Polyline, Popup, TileLayer, Tooltip, useMap } from "react-leaflet";
import { api } from "@/lib/api";
import { fmtAge, fmtNum, STATUS_COLORS, TRANSIT_COLOR } from "@/lib/format";
import type { Geofences, MapVessel, TrackPoint } from "@/lib/types";

const COLOMBO: [number, number] = [6.9514, 79.8478];
// The community OSM tile server has a usage policy and no SLA. Point NEXT_PUBLIC_TILE_URL at a
// commercial or self-hosted provider before significant public traffic.
const TILE_URL = process.env.NEXT_PUBLIC_TILE_URL || "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
const NM_TO_M = 1852;

const iconCache = new Map<string, L.DivIcon>();
function shipIcon(color: string, rotation: number, stationary: boolean, stale: boolean, selected: boolean): L.DivIcon {
  const rot = Math.round(rotation / 10) * 10;
  const key = `${color}|${rot}|${stationary}|${stale}|${selected}`;
  let icon = iconCache.get(key);
  if (!icon) {
    const size = selected ? 30 : 22;
    const opacity = stale ? 0.45 : 1;
    const shape = stationary
      ? `<circle cx="12" cy="12" r="5.5" fill="${color}" stroke="#fff" stroke-width="2"/>`
      : `<path d="M12 2 L19 21 L12 17 L5 21 Z" fill="${color}" stroke="#fff" stroke-width="1.6" stroke-linejoin="round" transform="rotate(${rot} 12 12)"/>`;
    const ring = selected ? `<circle cx="12" cy="12" r="11" fill="none" stroke="${color}" stroke-width="2"/>` : "";
    icon = L.divIcon({
      className: "ship-icon",
      html: `<svg width="${size}" height="${size}" viewBox="0 0 24 24" style="opacity:${opacity}" aria-hidden="true">${ring}${shape}</svg>`,
      iconSize: [size, size], iconAnchor: [size / 2, size / 2], popupAnchor: [0, -size / 2],
    });
    iconCache.set(key, icon);
  }
  return icon;
}

function FlyTo({ target }: { target: [number, number] | null }) {
  const map = useMap();
  useEffect(() => {
    if (target) map.flyTo(target, Math.max(map.getZoom(), 9), { duration: 0.8 });
  }, [target, map]);
  return null;
}

function FitBounds({ points }: { points: [number, number][] }) {
  const map = useMap();
  const sig = points.length ? `${points.length}:${points[0]}:${points[points.length - 1]}` : "";
  useEffect(() => {
    if (points.length > 1) map.fitBounds(L.latLngBounds(points), { padding: [40, 40], maxZoom: 9 });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sig, map]);
  return null;
}

/** Dashboard view: once vessels first arrive, frame them (plus Colombo) so ships outside the default view aren't missed. */
function FitOnFirstData({ points }: { points: [number, number][] }) {
  const map = useMap();
  const done = useRef(false);
  useEffect(() => {
    if (done.current || points.length === 0) return;
    done.current = true;
    map.fitBounds(L.latLngBounds([...points, COLOMBO]), { padding: [40, 40], maxZoom: 8 });
  }, [points, map]);
  return null;
}

export type VesselMapProps = {
  vessels: MapVessel[];
  selected?: string | null;
  onSelect?: (mmsi: string) => void;
  track?: TrackPoint[];
  height?: number | string;
  fit?: boolean;        // fit the view to the track + vessel + port (vessel page)
  showZones?: boolean;
};

export default function VesselMap({ vessels, selected, onSelect, track, height = 520, fit = false, showZones = true }: VesselMapProps) {
  const [zones, setZones] = useState<Geofences | null>(null);
  useEffect(() => {
    if (!showZones) return;
    const c = new AbortController();
    api.geofences(c.signal).then(setZones).catch(() => undefined);
    return () => c.abort();
  }, [showZones]);

  const flyTarget = useMemo(() => {
    const v = vessels.find((x) => x.mmsi === selected);
    return !fit && v ? ([v.lat, v.lon] as [number, number]) : null;
  }, [selected, vessels, fit]);

  const fitPoints = useMemo<[number, number][]>(() => {
    if (!fit) return [];
    return [...(track ?? []).map((p) => [p.lat, p.lon] as [number, number]), ...vessels.map((v) => [v.lat, v.lon] as [number, number]), COLOMBO];
  }, [fit, track, vessels]);

  const allPoints = useMemo<[number, number][]>(() => (fit ? [] : vessels.map((v) => [v.lat, v.lon] as [number, number])), [fit, vessels]);

  return (
    <div className="map-frame" style={{ height }}>
      <MapContainer center={COLOMBO} zoom={fit ? 7 : 7} minZoom={2} worldCopyJump scrollWheelZoom className="leaflet-map"
                    aria-label="Map of vessels near Colombo">
        <FitOnFirstData points={allPoints} />
        <TileLayer attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors' url={TILE_URL} />
        {zones && (
          <>
            <Circle center={COLOMBO} radius={zones.approach_radius_nm * NM_TO_M}
                    pathOptions={{ color: "#64748b", weight: 1, dashArray: "6 6", fillOpacity: 0.03 }}>
              <Tooltip sticky>Approximate {zones.approach_radius_nm} nm approach zone</Tooltip>
            </Circle>
            {zones.zones.map((z) => (
              <Polygon key={z.name} positions={z.polygon}
                       pathOptions={{ color: z.type === "harbour" ? "#16a34a" : "#d97706", weight: 1.5, dashArray: "4 4", fillOpacity: 0.12 }}>
                <Tooltip sticky>{z.name}: not surveyed port limits</Tooltip>
              </Polygon>
            ))}
          </>
        )}
        <CircleMarker center={COLOMBO} radius={5} pathOptions={{ color: "#0b2a4a", fillColor: "#fff", fillOpacity: 1, weight: 2 }}>
          <Tooltip>Port of Colombo (reference point)</Tooltip>
        </CircleMarker>

        {track && track.length > 1 && (
          <Polyline positions={track.map((p) => [p.lat, p.lon] as [number, number])} pathOptions={{ color: "#0a7c8c", weight: 3, opacity: 0.8 }} />
        )}

        {vessels.map((v) => {
          const color = (v.call_status && STATUS_COLORS[v.call_status]) || TRANSIT_COLOR;
          const stationary = (v.sog ?? 0) < 0.5;
          return (
            <Marker key={v.mmsi} position={[v.lat, v.lon]} icon={shipIcon(color, v.heading ?? v.cog ?? 0, stationary, v.stale, v.mmsi === selected)}
                    eventHandlers={{ click: () => onSelect?.(v.mmsi) }} keyboard title={v.name} alt={v.name} zIndexOffset={v.mmsi === selected ? 1000 : 0}>
              <Popup>
                <strong>{v.name}</strong><br />
                {v.imo ? `IMO ${v.imo}` : `MMSI ${v.mmsi}`}<br />
                {fmtNum(v.sog, 1, " kn")} · course {fmtNum(v.cog, 0, "°")}<br />
                Destination: {v.destination || "not reported"}{v.lk_port && !v.colombo_bound ? ` (Sri Lanka: ${v.lk_port})` : ""}<br />
                <span className="muted">{v.stale ? "STALE · " : ""}seen {fmtAge((Date.now() - new Date(v.observed_at).getTime()) / 60000)}</span><br />
                <Link href={`/vessel/${v.imo ?? v.mmsi}`}>Open vessel page</Link>
              </Popup>
            </Marker>
          );
        })}
        <FlyTo target={flyTarget} />
        {fit && <FitBounds points={fitPoints} />}
      </MapContainer>

      <div className="legend" aria-label="Map legend">
        {[["expected", "Inbound"], ["anchorage", "At anchorage"], ["berthed", "At berth"], ["departing", "Departing"]].map(([k, label]) => (
          <span key={k}><i className="dot" style={{ background: STATUS_COLORS[k] }} />{label}</span>
        ))}
        <span><i className="dot" style={{ background: TRANSIT_COLOR }} />Other traffic</span>
      </div>
    </div>
  );
}
