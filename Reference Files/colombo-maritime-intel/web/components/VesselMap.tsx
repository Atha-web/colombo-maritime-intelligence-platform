"use client";

import { CircleMarker, MapContainer, Popup, TileLayer } from "react-leaflet";

export type VesselPoint = {
  imo?: string | null;
  mmsi?: string | null;
  name: string;
  vessel_type?: string | null;
  latitude: number;
  longitude: number;
  speed_knots?: number | null;
  destination?: string | null;
  observed_at?: string | null;
  is_demo?: boolean;
};

export default function VesselMap({ vessels, height = 480 }: { vessels: VesselPoint[]; height?: number }) {
  const valid = vessels.filter(v => Number.isFinite(v.latitude) && Number.isFinite(v.longitude));
  const single = valid.length === 1 ? valid[0] : null;
  const center: [number, number] = single
    ? [single.latitude, single.longitude]
    : [6.9514, 79.8478];
  const zoom = single ? 6 : 5;
  return (
    <div className="map-frame" style={{ height }}>
      <MapContainer center={center} zoom={zoom} scrollWheelZoom className="leaflet-map">
        <TileLayer
          attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a>'
          url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
        />
        {valid.map((v, i) => (
          <CircleMarker key={`${v.imo || v.mmsi || v.name}-${i}`} center={[v.latitude, v.longitude]}
            radius={v.is_demo ? 8 : 6} pathOptions={{ color: v.is_demo ? "#ca8a04" : "#0f766e", fillOpacity: 0.85 }}>
            <Popup>
              <strong>{v.name}</strong><br />
              {v.vessel_type || "Commercial vessel"}<br />
              {v.imo ? `IMO ${v.imo}` : "IMO unavailable"}<br />
              {v.speed_knots != null ? `${v.speed_knots} kn` : "Speed unavailable"}<br />
              {v.destination || "Destination not reported"}<br />
              {v.is_demo ? "DEMO DATA" : "AIS/provider data"}
            </Popup>
          </CircleMarker>
        ))}
      </MapContainer>
    </div>
  );
}
