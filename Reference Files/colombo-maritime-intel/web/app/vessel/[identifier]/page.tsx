"use client";

import dynamic from "next/dynamic";
import Link from "next/link";
import { useEffect, useState } from "react";
import { useParams } from "next/navigation";
const VesselMap = dynamic(() => import("@/components/VesselMap"), { ssr: false });
const API = process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000";

type Vessel = {
  imo?: string | null; mmsi?: string | null; name: string; callsign?: string | null;
  vessel_type?: string | null; flag?: string | null; latitude?: number | null; longitude?: number | null;
  speed_knots?: number | null; course_deg?: number | null; heading_deg?: number | null;
  destination?: string | null; reported_eta?: string | null; observed_at?: string | null;
  position_source?: string | null; is_demo?: boolean; position_is_stale?: boolean;
};
type Eta = { available: boolean; predicted_arrival_utc?: string; distance_to_colombo_nm_great_circle?: number; method?: string; disclaimer?: string; reason?: string };

export default function VesselPage() {
  const params = useParams<{ identifier: string }>();
  const id = params.identifier;
  const [vessel, setVessel] = useState<Vessel | null>(null);
  const [eta, setEta] = useState<Eta | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    Promise.all([fetch(`${API}/api/v1/vessels/${encodeURIComponent(id)}`), fetch(`${API}/api/v1/vessels/${encodeURIComponent(id)}/eta`)]).then(async ([v, e]) => {
      if (!v.ok) throw new Error("Vessel not found in the connected catalogue");
      setVessel(await v.json()); setEta(e.ok ? await e.json() : null);
    }).catch(e => setError(e instanceof Error ? e.message : "Unable to load vessel"));
  }, [id]);

  return <main className="detail-page"><header className="topbar"><Link href="/" className="brand"><span className="brand-mark">CM</span><span>COLOMBO MARITIME <small>INTELLIGENCE</small></span></Link><Link href="/" className="back-link">← Dashboard</Link></header>
    {error && <div className="alert">{error}</div>}
    {!vessel && !error && <div className="loading-panel">Loading vessel information…</div>}
    {vessel && <>
      {vessel.is_demo && <div className="demo-banner"><strong>DEMO DATA</strong> — This is synthetic test information.</div>}
      <section className="detail-hero"><div><div className="eyebrow">VESSEL PROFILE</div><h1>{vessel.name}</h1><p>{vessel.vessel_type || "Commercial vessel"} · {vessel.flag || "Flag unavailable"}</p></div><span className="status-pill">{vessel.position_is_stale ? "POSITION MAY BE STALE" : "LATEST POSITION AVAILABLE"}</span></section>
      <div className="detail-grid">
        <div className="detail-card"><small>IMO</small><strong>{vessel.imo || "—"}</strong></div><div className="detail-card"><small>MMSI</small><strong>{vessel.mmsi || "—"}</strong></div><div className="detail-card"><small>Speed over ground</small><strong>{vessel.speed_knots ?? "—"} kn</strong></div><div className="detail-card"><small>Course</small><strong>{vessel.course_deg ?? "—"}°</strong></div>
      </div>
      <section className="content-section"><div className="section-heading"><div><div className="eyebrow">POSITION</div><h2>Last known location</h2></div><span className="refresh-label">Received: {vessel.observed_at ? new Date(vessel.observed_at).toLocaleString() : "—"}</span></div>
        {vessel.latitude != null && vessel.longitude != null ? <VesselMap height={440} vessels={[{ name: vessel.name, imo: vessel.imo, mmsi: vessel.mmsi, latitude: vessel.latitude, longitude: vessel.longitude, speed_knots: vessel.speed_knots, destination: vessel.destination, is_demo: vessel.is_demo }]} /> : <div className="loading-panel">No position is currently available.</div>}
      </section>
      <section className="content-section"><div className="eyebrow">ARRIVAL ESTIMATE</div><h2>Indicative ETA to Colombo</h2>{eta?.available ? <div className="eta-panel"><strong>{new Date(eta.predicted_arrival_utc!).toLocaleString()}</strong><span>{eta.distance_to_colombo_nm_great_circle} nautical miles (great-circle distance)</span><p>{eta.disclaimer}</p></div> : <p className="subheading">{eta?.reason || "The baseline ETA is unavailable."}</p>}</section>
      <p className="disclaimer">This estimate is a simple speed-and-distance screening calculation, not a navigational route prediction. It does not include sea lanes, weather, traffic separation schemes, anchorage queues or port instructions.</p>
    </>}
  </main>;
}
