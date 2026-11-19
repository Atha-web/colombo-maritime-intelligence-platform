"use client";

import dynamic from "next/dynamic";
import Link from "next/link";
import { FormEvent, useCallback, useEffect, useState } from "react";
import type { VesselPoint } from "@/components/VesselMap";

const VesselMap = dynamic(() => import("@/components/VesselMap"), { ssr: false, loading: () => <div className="map-loading">Loading vessel map…</div> });
const API = process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000";

type Summary = { expected_arrivals: number; expected_departures: number; at_anchorage: number; berthed: number; departed_24h: number; tracked_vessels: number; latest_ais_at?: string | null; demo_mode: boolean };
type Departure = { imo?: string | null; mmsi?: string | null; name: string; vessel_type?: string | null; departure_predicted?: string | null; departure_actual?: string | null; terminal_name?: string | null; status: string; is_demo: boolean };
type Berth = { berth_code: string; berth_name?: string | null; terminal_name?: string | null; vessel_name?: string | null; port_call_status?: string | null; berth_time_actual?: string | null; departure_predicted?: string | null; departure_actual?: string | null; data_source?: string | null };
type Arrival = { imo?: string | null; mmsi?: string | null; name: string; vessel_type?: string | null; eta_reported?: string | null; eta_predicted?: string | null; status: string; source?: string | null; is_demo: boolean };
type SearchResult = { imo?: string | null; mmsi?: string | null; name: string; vessel_type?: string | null; flag?: string | null; latitude?: number | null; longitude?: number | null; is_demo?: boolean };

function fmt(value?: string | null) {
  if (!value) return "—";
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? value : d.toLocaleString();
}

export default function HomePage() {
  const [summary, setSummary] = useState<Summary | null>(null);
  const [vessels, setVessels] = useState<VesselPoint[]>([]);
  const [arrivals, setArrivals] = useState<Arrival[]>([]);
  const [departures, setDepartures] = useState<Departure[]>([]);
  const [berths, setBerths] = useState<Berth[]>([]);
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<SearchResult[]>([]);
  const [searchSource, setSearchSource] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [liveConnected, setLiveConnected] = useState(false);

  const refresh = useCallback(async () => {
    try {
      const [s, m, a, d, b] = await Promise.all([
        fetch(`${API}/api/v1/dashboard/summary`, { cache: "no-store" }),
        fetch(`${API}/api/v1/port/colombo/map`, { cache: "no-store" }),
        fetch(`${API}/api/v1/port/colombo/arrivals`, { cache: "no-store" }),
        fetch(`${API}/api/v1/port/colombo/departures`, { cache: "no-store" }),
        fetch(`${API}/api/v1/port/colombo/berths`, { cache: "no-store" }),
      ]);
      if (!s.ok || !m.ok || !a.ok || !d.ok || !b.ok) throw new Error("API returned an error. Check that the backend is running.");
      const sj = await s.json(), mj = await m.json(), aj = await a.json(), dj = await d.json(), bj = await b.json();
      setSummary(sj); setVessels(mj.vessels || []); setArrivals(aj.arrivals || []); setDepartures(dj.departures || []); setBerths(bj.berths || []);
      setError("");
    } catch (e) { setError(e instanceof Error ? e.message : "Unable to load dashboard data"); }
  }, []);

  useEffect(() => { void refresh(); const timer = setInterval(refresh, 30000); return () => clearInterval(timer); }, [refresh]);

  useEffect(() => {
    const wsUrl = `${API.replace(/^http/, "ws")}/ws/v1/vessels`;
    let socket: WebSocket | null = null;
    let reconnectTimer: ReturnType<typeof setTimeout> | undefined;
    let disposed = false;

    const connect = () => {
      if (disposed) return;
      try {
        socket = new WebSocket(wsUrl);
        socket.onopen = () => setLiveConnected(true);
        socket.onmessage = (event) => {
          try {
            const message = JSON.parse(event.data);
            if (message.type === "vessel_positions" && Array.isArray(message.data)) {
              setVessels(message.data as VesselPoint[]);
            }
          } catch { /* Keep the last valid snapshot and HTTP refresh fallback. */ }
        };
        socket.onclose = () => {
          setLiveConnected(false);
          if (!disposed) reconnectTimer = setTimeout(connect, 5000);
        };
        socket.onerror = () => socket?.close();
      } catch {
        setLiveConnected(false);
        if (!disposed) reconnectTimer = setTimeout(connect, 10000);
      }
    };

    connect();
    return () => {
      disposed = true;
      if (reconnectTimer) clearTimeout(reconnectTimer);
      socket?.close();
    };
  }, []);

  async function doSearch(event: FormEvent) {
    event.preventDefault();
    if (query.trim().length < 2) return;
    setLoading(true); setError(""); setResults([]);
    try {
      const response = await fetch(`${API}/api/v1/vessels/search?q=${encodeURIComponent(query.trim())}`);
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "Search failed");
      setResults(data.results || []); setSearchSource(data.source || "");
    } catch (e) { setError(e instanceof Error ? e.message : "Search failed"); }
    finally { setLoading(false); }
  }

  return (
    <main>
      <header className="topbar">
        <Link href="/" className="brand"><span className="brand-mark">CM</span><span>COLOMBO MARITIME <small>INTELLIGENCE</small></span></Link>
        <nav><a href="#tracking">Vessel tracking</a><a href="#arrivals">Arrivals</a><a href="#berths">Berths</a><a href="#departures">Departures</a></nav>
        <span className="public-tag">PUBLIC PLATFORM</span>
      </header>

      <section className="hero">
        <div className="hero-copy">
          <div className="eyebrow">GLOBAL COMMERCIAL VESSELS · SRI LANKA</div>
          <h1>Know what’s<br /><em>coming to Colombo.</em></h1>
          <p>Search commercial vessels, follow AIS positions and explore Colombo port arrival intelligence in one place.</p>
        </div>
        <form className="search-panel" onSubmit={doSearch}>
          <label htmlFor="vessel-search">Find a vessel</label>
          <div className="search-row"><input id="vessel-search" value={query} onChange={e => setQuery(e.target.value)} placeholder="Vessel name, IMO or MMSI" /><button type="submit" disabled={loading}>{loading ? "Searching…" : "Search"}</button></div>
          <div className="search-hint">Search coverage depends on the active vessel catalogue and provider subscription.</div>
          {results.length > 0 && <div className="search-results">
            <div className="results-meta">{results.length} result(s) · {searchSource}</div>
            {results.map((r, i) => <Link key={`${r.imo || r.mmsi || r.name}-${i}`} href={`/vessel/${r.imo || r.mmsi || encodeURIComponent(r.name)}`} className="search-result">
              <span><strong>{r.name}</strong><small>{r.vessel_type || "Commercial vessel"} · IMO {r.imo || "—"} · MMSI {r.mmsi || "—"}</small></span><span>View →</span>
            </Link>)}
          </div>}
          {results.length === 0 && searchSource && <div className="search-hint">No matching vessel found in the connected catalogue.</div>}
        </form>
      </section>

      {error && <div className="alert">{error}</div>}
      {summary?.demo_mode && <div className="demo-banner"><strong>DEMO MODE</strong> — Synthetic demonstration vessels are displayed until real provider credentials and licensed feeds are configured. Do not treat these as live ship positions or operational schedules.</div>}

      <section className="content-section">
        <div className="section-heading"><div><div className="eyebrow">COLOMBO PORT OVERVIEW</div><h2>Port activity at a glance</h2></div><div className="refresh-label">Auto-refreshes every 30 seconds</div></div>
        <div className="stats-grid">
          <Stat title="Expected arrivals" value={summary?.expected_arrivals} icon="↘" />
          <Stat title="At anchorage" value={summary?.at_anchorage} icon="⚓" />
          <Stat title="Alongside berths" value={summary?.berthed} icon="▤" />
          <Stat title="Expected departures" value={summary?.expected_departures} icon="↗" />
          <Stat title="Tracked vessels" value={summary?.tracked_vessels} icon="◉" />
        </div>
      </section>

      <section className="content-section" id="tracking">
        <div className="section-heading"><div><div className="eyebrow">AIS POSITION MONITORING</div><h2>Vessels on the map</h2><p className="subheading">Latest positions stored by the connected data feeds.</p></div><span className={`live-label ${liveConnected ? "is-live" : "is-polling"}`}><i /> {liveConnected ? "UPDATE CHANNEL CONNECTED" : "HTTP POLLING"}</span></div>
        <VesselMap vessels={vessels} height={490} />
        <div className="map-foot"><span>Map: © OpenStreetMap contributors</span><span>Latest received AIS: {fmt(summary?.latest_ais_at)}</span></div>
      </section>

      <section className="content-section" id="arrivals">
        <div className="section-heading"><div><div className="eyebrow">VESSEL CALLS</div><h2>Upcoming Colombo arrivals</h2><p className="subheading">Reported and predicted times are kept separate.</p></div><span className="count-pill">{arrivals.length} records</span></div>
        <div className="table-wrap"><table><thead><tr><th>Vessel</th><th>Type</th><th>AIS / reported ETA</th><th>System ETA</th><th>Status</th></tr></thead><tbody>
          {arrivals.map((a, i) => <tr key={`${a.imo || a.mmsi || a.name}-${i}`}><td><strong>{a.name}</strong><small>IMO {a.imo || "—"} · MMSI {a.mmsi || "—"}</small></td><td>{a.vessel_type || "—"}</td><td>{fmt(a.eta_reported)}</td><td>{fmt(a.eta_predicted)}</td><td><span className={`status status-${a.status}`}>{a.is_demo ? "DEMO · " : ""}{a.status}</span></td></tr>)}
          {arrivals.length === 0 && <tr><td colSpan={5} className="empty">No arrival records have been ingested yet.</td></tr>}
        </tbody></table></div>
      </section>



      <section className="content-section" id="berths">
        <div className="section-heading"><div><div className="eyebrow">TERMINAL OPERATIONS</div><h2>Colombo berth monitoring</h2><p className="subheading">Occupancy appears when berth records and authorized terminal events are integrated.</p></div><span className="count-pill">{berths.length} berths</span></div>
        <div className="table-wrap"><table><thead><tr><th>Berth</th><th>Terminal</th><th>Current vessel</th><th>Berth status</th><th>Actual alongside</th><th>Predicted departure</th></tr></thead><tbody>
          {berths.map((b, i) => <tr key={`${b.terminal_name || "terminal"}-${b.berth_code}-${i}`}><td><strong>{b.berth_name || b.berth_code}</strong><small>{b.berth_code}</small></td><td>{b.terminal_name || "—"}</td><td>{b.vessel_name || "—"}</td><td>{b.port_call_status || "Unoccupied / unreported"}</td><td>{fmt(b.berth_time_actual)}</td><td>{fmt(b.departure_predicted)}</td></tr>)}
          {berths.length === 0 && <tr><td colSpan={6} className="empty">Berth data is not connected yet. An SLPA or terminal-authorized feed is required for confirmed occupancy.</td></tr>}
        </tbody></table></div>
      </section>

      <section className="content-section" id="departures">
        <div className="section-heading"><div><div className="eyebrow">VESSEL SAILINGS</div><h2>Upcoming Colombo departures</h2><p className="subheading">Predicted and actual departure timestamps remain distinct.</p></div><span className="count-pill">{departures.length} records</span></div>
        <div className="table-wrap"><table><thead><tr><th>Vessel</th><th>Type</th><th>Terminal</th><th>Predicted departure</th><th>Actual departure</th></tr></thead><tbody>
          {departures.map((d, i) => <tr key={`${d.imo || d.mmsi || d.name}-${i}`}><td><strong>{d.name}</strong><small>IMO {d.imo || "—"} · MMSI {d.mmsi || "—"}</small></td><td>{d.vessel_type || "—"}</td><td>{d.terminal_name || "—"}</td><td>{fmt(d.departure_predicted)}</td><td>{fmt(d.departure_actual)}</td></tr>)}
          {departures.length === 0 && <tr><td colSpan={5} className="empty">No departure records are available yet.</td></tr>}
        </tbody></table></div>
      </section>

      <section className="content-section" id="about">
        <div className="about-grid"><div><div className="eyebrow">DATA TRANSPARENCY</div><h2>Signals, not assumptions.</h2><p className="subheading">The platform separates AIS-reported facts, official port events and model estimates. A vessel's AIS destination or estimated arrival is not a confirmed berth booking.</p></div>
          <div className="legend-list"><Legend dot="green" title="AIS-reported" text="Position and voyage information supplied through an AIS data provider."/><Legend dot="blue" title="Official port event" text="Port schedule or confirmed event supplied by SLPA or a terminal."/><Legend dot="gold" title="System prediction" text="Calculated estimate; accuracy depends on historical and operational data."/></div></div>
      </section>
      <footer><span>© {new Date().getFullYear()} Colombo Maritime Intelligence</span><span>Indicative information only · Not for navigation or vessel dispatch</span></footer>
    </main>
  );
}

function Stat({ title, value, icon }: { title: string; value?: number; icon: string }) {
  return <div className="stat-card"><span className="stat-icon">{icon}</span><span className="stat-title">{title}</span><strong>{value ?? "—"}</strong></div>;
}
function Legend({ dot, title, text }: { dot: string; title: string; text: string }) {
  return <div className="legend-item"><span className={`legend-dot ${dot}`} /><div><strong>{title}</strong><p>{text}</p></div></div>;
}
