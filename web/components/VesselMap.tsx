"use client";

import * as maplibregl from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { fmtAge, fmtNum, STATUS_COLORS, TRANSIT_COLOR } from "@/lib/format";
import { boundsOf, circleRing, COLOMBO, fallBackIfStyleFails, iconName, inboundShips, isColomboShip, LngLat, MapViewName, vesselFeatures } from "@/lib/map";
import type { MapVessel, TrackPoint } from "@/lib/types";

// OpenFreeMap needs no API key and has no SLA. NEXT_PUBLIC_MAP_STYLE_URL accepts any MapLibre style URL.
const STYLE_URL = process.env.NEXT_PUBLIC_MAP_STYLE_URL || "https://tiles.openfreemap.org/styles/liberty";
// The bundler cannot find MapLibre's worker by itself: this publishes it as a static file.
maplibregl.setWorkerUrl(new URL("maplibre-gl/dist/maplibre-gl-worker.mjs", import.meta.url).toString());

const COLOMBO_ZOOM = 10;
const VIEWS: { id: MapViewName; label: string }[] = [
  { id: "colombo", label: "Colombo" }, { id: "inbound", label: "Inbound" }, { id: "world", label: "World" },
];

const empty: GeoJSON.FeatureCollection = { type: "FeatureCollection", features: [] };

/** Ship markers are drawn once per colour: an arrow when moving, a dot when stopped. */
function shipImage(color: string, stationary: boolean): ImageData {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 48;
  const ctx = canvas.getContext("2d")!;
  ctx.scale(2, 2);
  const shape = new Path2D(stationary ? "M12 6.5a5.5 5.5 0 1 0 0 11a5.5 5.5 0 1 0 0-11Z" : "M12 2L19 21L12 17L5 21Z");
  ctx.fillStyle = color;
  ctx.strokeStyle = "#fff";
  ctx.lineJoin = "round";
  ctx.lineWidth = 1.8;
  ctx.fill(shape);
  ctx.stroke(shape);
  return ctx.getImageData(0, 0, 48, 48);
}

/** Built from DOM nodes, never HTML strings: names and destinations are typed by ship crews. */
function popupContent(v: MapVessel): HTMLElement {
  const box = document.createElement("div");
  const line = (text: string, tag = "div", className = "") => {
    const el = box.appendChild(document.createElement(tag));
    el.textContent = text;
    el.className = className;
    return el;
  };
  line(v.name, "strong");
  line(v.imo ? `IMO ${v.imo}` : `MMSI ${v.mmsi}`);
  line(`${fmtNum(v.sog, 1, " kn")} · course ${fmtNum(v.cog, 0, "°")}`);
  line(`Destination: ${v.destination || "not reported"}${v.lk_port && !v.colombo_bound ? ` (Sri Lanka: ${v.lk_port})` : ""}`);
  line(`${v.stale ? "STALE · " : ""}seen ${fmtAge((Date.now() - new Date(v.observed_at).getTime()) / 60000)}`, "div", "muted");
  (line("Open vessel page", "a") as HTMLAnchorElement).href = `/vessel/${encodeURIComponent(v.imo ?? v.mmsi)}`;
  return box;
}

function addLayers(map: maplibregl.Map) {
  for (const color of new Set([...Object.values(STATUS_COLORS), TRANSIT_COLOR])) {
    for (const stationary of [true, false]) map.addImage(iconName(color, stationary), shipImage(color, stationary), { pixelRatio: 2 });
  }
  for (const id of ["zones", "track", "port", "ships"]) map.addSource(id, { type: "geojson", data: empty });
  const zoneColor: maplibregl.ExpressionSpecification = ["match", ["get", "kind"], "harbour", "#16a34a", "approach", "#64748b", "#d97706"];
  map.addLayer({ id: "zone-fill", type: "fill", source: "zones", paint: { "fill-color": zoneColor, "fill-opacity": ["match", ["get", "kind"], "approach", 0.04, 0.12] } });
  map.addLayer({ id: "zone-line", type: "line", source: "zones", paint: { "line-color": zoneColor, "line-width": 1.5, "line-dasharray": [3, 3] } });
  map.addLayer({ id: "track", type: "line", source: "track", paint: { "line-color": "#0a7c8c", "line-width": 3, "line-opacity": 0.8 } });
  map.addLayer({ id: "port", type: "circle", source: "port", paint: { "circle-radius": 5, "circle-color": "#fff", "circle-stroke-color": "#0b2a4a", "circle-stroke-width": 2 } });
  map.addLayer({
    id: "ship-ring", type: "circle", source: "ships", filter: ["get", "selected"],
    paint: { "circle-radius": 16, "circle-opacity": 0, "circle-stroke-color": "#0b2a4a", "circle-stroke-width": 2 },
  });
  map.addLayer({
    id: "ships", type: "symbol", source: "ships",
    layout: {
      "icon-image": ["get", "icon"], "icon-rotate": ["get", "rotation"], "icon-rotation-alignment": "map",
      "icon-size": ["case", ["get", "selected"], 1.3, 1], "icon-allow-overlap": true, "icon-ignore-placement": true,
      "symbol-sort-key": ["get", "order"],
    },
    paint: { "icon-opacity": ["get", "opacity"] },
  });
}

const setData = (map: maplibregl.Map, id: string, data: GeoJSON.GeoJSON) => (map.getSource(id) as maplibregl.GeoJSONSource).setData(data);

export type VesselMapProps = {
  vessels: MapVessel[];
  selected?: string | null;
  onSelect?: (mmsi: string) => void;
  track?: TrackPoint[];
  height?: number | string;
  fit?: boolean;        // fit the view to the track + vessel + port (vessel page); otherwise show the view switch
  showZones?: boolean;
};

export default function VesselMap({ vessels, selected, onSelect, track, height = 520, fit = false, showZones = true }: VesselMapProps) {
  const box = useRef<HTMLDivElement>(null);
  const [map, setMap] = useState<maplibregl.Map | null>(null);
  const [failed, setFailed] = useState(false);
  const [plain, setPlain] = useState(false); // the background map style could not be loaded
  const [view, setView] = useState<MapViewName>("colombo");
  const [colomboOnly, setColomboOnly] = useState(false);
  const [offScreen, setOffScreen] = useState(false); // no ship is inside the Colombo view
  const latest = useRef({ vessels, onSelect });
  latest.current = { vessels, onSelect };

  useEffect(() => {
    let m: maplibregl.Map;
    try {
      m = new maplibregl.Map({
        container: box.current!, style: STYLE_URL, center: COLOMBO, zoom: fit ? 6 : COLOMBO_ZOOM,
        dragRotate: false, pitchWithRotate: false, attributionControl: { compact: true },
      });
    } catch {
      setFailed(true); // no WebGL
      return;
    }
    const stopWaiting = fallBackIfStyleFails(m, () => setPlain(true));
    m.touchZoomRotate.disableRotation();
    m.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
    m.addControl(new maplibregl.ScaleControl({ unit: "nautical" }), "bottom-right");
    const popup = new maplibregl.Popup({ offset: 12 });
    const hover = new maplibregl.Popup({ closeButton: false, closeOnClick: false, offset: 8 });
    m.once("load", () => {
      addLayers(m);
      setData(m, "port", { type: "Feature", geometry: { type: "Point", coordinates: COLOMBO }, properties: {} });
      setMap(m);
    });
    m.on("click", "ships", (e) => {
      const v = latest.current.vessels.find((x) => x.mmsi === e.features?.[0]?.properties.mmsi);
      if (!v) return;
      popup.setLngLat([v.lon, v.lat]).setDOMContent(popupContent(v)).addTo(m);
      latest.current.onSelect?.(v.mmsi);
    });
    m.on("mouseenter", "ships", () => { m.getCanvas().style.cursor = "pointer"; });
    m.on("mouseleave", "ships", () => { m.getCanvas().style.cursor = ""; });
    for (const layer of ["zone-fill", "port"]) {
      m.on("mousemove", layer, (e) => {
        const name = layer === "port" ? "Port of Colombo (reference point)" : e.features?.[0]?.properties.name;
        hover.setLngLat(e.lngLat).setText(String(name)).addTo(m);
      });
      m.on("mouseleave", layer, () => hover.remove());
    }
    return () => { stopWaiting(); setMap(null); m.remove(); };
  }, [fit]);

  const shown = colomboOnly ? vessels.filter(isColomboShip) : vessels;

  useEffect(() => {
    if (map) setData(map, "ships", vesselFeatures(colomboOnly ? vessels.filter(isColomboShip) : vessels, selected));
  }, [map, vessels, selected, colomboOnly]);

  useEffect(() => {
    if (!map || !showZones) return;
    const c = new AbortController();
    api.geofences(c.signal).then((g) => {
      const zone = (name: string, kind: string, ring: LngLat[]): GeoJSON.Feature => ({
        type: "Feature", properties: { name, kind }, geometry: { type: "Polygon", coordinates: [ring] },
      });
      setData(map, "zones", {
        type: "FeatureCollection",
        features: [ // largest first, so hovering names the smallest zone under the pointer
          zone(`Approximate ${g.approach_radius_nm} nm approach zone`, "approach", circleRing(COLOMBO, g.approach_radius_nm)),
          ...g.zones.map((z) => zone(`${z.name}: not surveyed port limits`, z.type, [...z.polygon, z.polygon[0]].map(([lat, lon]): LngLat => [lon, lat]))),
        ],
      });
    }).catch(() => undefined);
    return () => c.abort();
  }, [map, showZones]);

  useEffect(() => {
    if (!map) return;
    const line = (track ?? []).map((p): LngLat => [p.lon, p.lat]);
    setData(map, "track", line.length > 1 ? { type: "Feature", properties: {}, geometry: { type: "LineString", coordinates: line } } : empty);
  }, [map, track]);

  // Vessel page: frame the track, the ship and Colombo, again only when they change.
  const fitPoints: LngLat[] = fit ? [...(track ?? []).map((p): LngLat => [p.lon, p.lat]), ...vessels.map((v): LngLat => [v.lon, v.lat]), COLOMBO] : [];
  const fitSig = `${fitPoints.length}:${fitPoints[0]}:${fitPoints[fitPoints.length - 1]}`;
  useEffect(() => {
    const bounds = boundsOf(fitPoints);
    if (map && fit && fitPoints.length > 1 && bounds) map.fitBounds(bounds, { padding: 40, maxZoom: 9, duration: 0 });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [map, fit, fitSig]);

  const show = (next: MapViewName) => {
    setView(next);
    if (!map) return;
    if (next === "colombo") map.flyTo({ center: COLOMBO, zoom: COLOMBO_ZOOM });
    else if (next === "world") map.flyTo({ center: [40, 15], zoom: 0.8 });
    else {
      const bounds = boundsOf([...inboundShips(vessels).map((v): LngLat => [v.lon, v.lat]), COLOMBO]);
      if (bounds) map.fitBounds(bounds, { padding: 50, maxZoom: 8 });
    }
  };

  // Follow a ship picked in a list (not one clicked on the map, which is already in view).
  useEffect(() => {
    const v = latest.current.vessels.find((x) => x.mmsi === selected);
    if (map && !fit && v && !map.getBounds().contains([v.lon, v.lat])) map.flyTo({ center: [v.lon, v.lat], zoom: Math.max(map.getZoom(), 7) });
  }, [map, selected, fit]);

  useEffect(() => {
    if (!map || fit) return;
    const check = () => {
      const area = map.getBounds();
      setOffScreen(vessels.length > 0 && !vessels.some((v) => area.contains([v.lon, v.lat])));
    };
    check();
    map.on("moveend", check);
    return () => { map.off("moveend", check); };
  }, [map, vessels, fit]);

  return (
    <div className="map-frame" style={{ height }}>
      <div ref={box} className="map-canvas" role="region" aria-label="Map of vessels near Colombo" />
      {!map && <div className="map-loading">{failed ? "The map needs WebGL, which this browser does not provide. The ship lists below still work." : "Loading map…"}</div>}

      {!fit && (
        <div className="map-controls">
          <div className="map-views" role="group" aria-label="Map view">
            {VIEWS.map((v) => <button key={v.id} type="button" aria-pressed={view === v.id} onClick={() => show(v.id)}>{v.label}</button>)}
          </div>
          <label className="map-filter">
            <input type="checkbox" checked={colomboOnly} onChange={(e) => setColomboOnly(e.target.checked)} />
            Colombo ships only{colomboOnly ? ` (${shown.length})` : ""}
          </label>
          {offScreen && <p className="map-note" role="status">No AIS positions in this area. That does not mean no ships are here: the feed may not cover it.</p>}
        </div>
      )}

      {plain && <p className="map-note map-plain" role="status">Background map unavailable. Ships are shown on a plain background.</p>}

      <div className="legend" aria-label="Map legend">
        {[["expected", "Inbound"], ["anchorage", "At anchorage"], ["berthed", "At berth"], ["departing", "Departing"]].map(([k, label]) => (
          <span key={k}><i className="dot" style={{ background: STATUS_COLORS[k] }} />{label}</span>
        ))}
        <span><i className="dot" style={{ background: TRANSIT_COLOR }} />Other traffic</span>
      </div>
    </div>
  );
}
