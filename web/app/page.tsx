"use client";

import { useState } from "react";
import { CallsTable, TableKind } from "@/components/CallsTable";
import MapView from "@/components/MapView";
import { SearchBox } from "@/components/SearchBox";
import { StatusBadge } from "@/components/Chips";
import { Freshness, Kpi } from "@/components/ui";
import { api } from "@/lib/api";
import { fmtAge, fmtNum, fmtRelative, fmtTime } from "@/lib/format";
import type { CallsResponse } from "@/lib/types";
import { useLiveVessels } from "@/lib/useLiveVessels";
import { usePolling } from "@/lib/usePolling";

const TABS: { kind: Exclude<TableKind, "schedule">; label: string; summaryKey: "expected_arrivals" | "at_anchorage" | "at_berth" | "departing_next_24h" }[] = [
  { kind: "arrivals", label: "Inbound", summaryKey: "expected_arrivals" },
  { kind: "anchorage", label: "At anchorage", summaryKey: "at_anchorage" },
  { kind: "berths", label: "At berth", summaryKey: "at_berth" },
  { kind: "departures", label: "Departures", summaryKey: "departing_next_24h" },
];

const FETCHERS: Record<string, (s: AbortSignal) => Promise<CallsResponse>> = {
  arrivals: api.arrivals, anchorage: api.anchorage, berths: api.berths, departures: api.departures,
};

export default function Dashboard() {
  const [tab, setTab] = useState<(typeof TABS)[number]["kind"]>("arrivals");
  const [selected, setSelected] = useState<string | null>(null);
  const summary = usePolling((s) => api.summary(s), 20000);
  const calls = usePolling((s) => FETCHERS[tab](s), 20000, [tab]);
  const next = usePolling((s) => api.arrivals(s), 20000);
  const awaiting = usePolling((s) => api.scheduled(s), 60000);
  const live = useLiveVessels();
  const s = summary.data;
  const ageSeconds = s?.latest_position_at ? Math.max(0, (Date.now() - new Date(s.latest_position_at).getTime()) / 1000) : null;

  return (
    <div className="stack" style={{ gap: 18 }}>
      <section aria-labelledby="h-search" className="hero">
        <h1 id="h-search">Track vessels worldwide, with Colombo port intelligence</h1>
        <p>Search any vessel by name, IMO or MMSI to see where it is. For ships calling at Colombo, see predicted arrival, berthing and departure times.</p>
        <SearchBox />
      </section>

      <section aria-label="Port summary" className="kpis">
        <Kpi icon="inbound" value={s?.expected_arrivals ?? "–"} label="Inbound" />
        <Kpi icon="anchor" value={s?.at_anchorage ?? "–"} label="At anchorage" />
        <Kpi icon="berth" value={s?.at_berth ?? "–"} label="At berth" href="/berths" />
        <Kpi icon="depart" value={s?.departing_next_24h ?? "–"} label="Departing in 24 h" />
        <Kpi icon="done" value={s?.departed_24h ?? "–"} label="Departed in 24 h" />
        <Kpi icon="ship" value={s?.tracked_vessels ?? "–"} label="Recently tracked vessels" />
      </section>
      {summary.error && <p className="notice error" role="alert">{summary.error}</p>}

      <div className="split">
        <section aria-labelledby="h-map" className="card">
          <div className="card-head">
            <h2 id="h-map">Live map (worldwide)</h2>
            <Freshness ageSeconds={ageSeconds} />
          </div>
          {live.error && <p className="notice error" role="alert">{live.error}</p>}
          <MapView vessels={live.vessels} selected={selected} onSelect={setSelected} height="clamp(520px, 75vh, 780px)" />
          <p className="muted small" style={{ marginTop: 10 }}>
            {live.mode === "live" ? "Live push updates" : live.mode === "polling" ? "Refreshing every 30 s" : "Connecting…"}
            {live.updatedAt ? ` · updated ${fmtAge((Date.now() - live.updatedAt) / 60000)}` : ""}
            {s?.latest_position_at ? ` · newest position ${fmtTime(s.latest_position_at)}` : ""}. Colours show Colombo port-call
            status; faded markers have a stale position; dashed zones are approximate, not surveyed port limits.
            {s?.window_note ? ` ${s.window_note}` : ""}
          </p>
        </section>

        <section aria-labelledby="h-next" className="card">
          <div className="card-head"><h2 id="h-next">Next arrivals</h2><a href="/schedule" className="small">All arrivals →</a></div>
          {next.loading && !next.data ? <p className="empty">Loading…</p> : (next.data?.calls.length ?? 0) === 0 ? (
            <p className="empty">No inbound vessels are tracked yet. Ships appear here once the feed reports one heading for Colombo.</p>
          ) : (
            <ul className="side-list">
              {next.data!.calls.slice(0, 12).map((c) => (
                <li key={c.id} className={selected === c.vessel.mmsi ? "selected" : undefined} onClick={() => setSelected(c.vessel.mmsi)}>
                  <div className="top">
                    <a className="vessel-link" href={`/vessel/${c.vessel.imo ?? c.vessel.mmsi}`}>{c.vessel.name}</a>
                    <StatusBadge status={c.status} label={c.status_label} />
                  </div>
                  <span className="muted small">
                    {c.vessel.category_label}{c.distance_nm != null ? ` · ${fmtNum(c.distance_nm, 0)} nm out` : ""}
                  </span>
                  <span className="small">
                    {c.eta?.at ? <>ETA <b className="mono">{fmtTime(c.eta.at)}</b> <span className="muted">({fmtRelative(c.eta.at)})</span></>
                      : c.eta_reported ? <>Reported ETA <b className="mono">{fmtTime(c.eta_reported)}</b></> : <span className="muted">ETA not available</span>}
                  </span>
                </li>
              ))}
            </ul>
          )}
          {(awaiting.data?.count ?? 0) > 0 && (
            <p className="small" style={{ marginTop: 12 }}>
              <a href="/schedule">{awaiting.data!.count} more on berthing schedules, awaiting AIS →</a>
            </p>
          )}
        </section>
      </div>

      <section aria-labelledby="h-calls" className="card">
        <div className="card-head"><h2 id="h-calls">Colombo port calls</h2></div>
        <div role="tablist" aria-label="Port-call categories" className="tabs">
          {TABS.map((t) => (
            <button key={t.kind} role="tab" aria-selected={tab === t.kind} aria-controls="calls-panel" id={`tab-${t.kind}`}
                    onClick={() => setTab(t.kind)}>
              {t.label}{s ? ` (${s[t.summaryKey]})` : ""}
            </button>
          ))}
        </div>
        <div role="tabpanel" id="calls-panel" aria-labelledby={`tab-${tab}`}>
          {calls.error && <p className="notice error" role="alert">{calls.error}</p>}
          {calls.loading && !calls.data ? <p className="empty">Loading…</p> :
            <CallsTable kind={tab} calls={calls.data?.calls ?? []} selected={selected} onSelect={setSelected} />}
        </div>
      </section>
    </div>
  );
}
