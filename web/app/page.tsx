"use client";

import { useState } from "react";
import { CallsTable, TableKind } from "@/components/CallsTable";
import MapView from "@/components/MapView";
import { SearchBox } from "@/components/SearchBox";
import { api } from "@/lib/api";
import { fmtAge, fmtTime } from "@/lib/format";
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
  const live = useLiveVessels();
  const s = summary.data;

  return (
    <div className="stack" style={{ gap: 16 }}>
      <section aria-labelledby="h-search" className="stack">
        <h1 id="h-search">Track vessels to and from the Port of Colombo</h1>
        <p className="muted" style={{ margin: 0 }}>
          Search any commercial vessel by name, IMO or MMSI. See where it is, when it is predicted to arrive, berth and depart.
        </p>
        <SearchBox />
      </section>

      <section aria-label="Port summary" className="kpis">
        {[
          ["Inbound", s?.expected_arrivals], ["At anchorage", s?.at_anchorage], ["At berth", s?.at_berth],
          ["Departing in 24 h", s?.departing_next_24h], ["Departed in 24 h", s?.departed_24h], ["Vessels on map", s?.tracked_vessels],
        ].map(([label, value]) => (
          <div className="kpi" key={label as string}>
            <div className="value mono">{value ?? "–"}</div>
            <div className="label">{label}</div>
          </div>
        ))}
      </section>
      {summary.error && <p className="notice error" role="alert">{summary.error}</p>}

      <section aria-labelledby="h-map" className="card">
        <div className="spread">
          <h2 id="h-map">Live map</h2>
          <span className="muted small" aria-live="polite">
            {live.mode === "live" ? "Live (push updates)" : live.mode === "polling" ? "Refreshing every 15 s" : "Connecting…"}
            {live.updatedAt ? ` · updated ${fmtAge((Date.now() - live.updatedAt) / 60000)}` : ""}
            {s?.latest_position_at ? ` · newest position ${fmtTime(s.latest_position_at)}` : ""}
          </span>
        </div>
        {live.error && <p className="notice error" role="alert">{live.error}</p>}
        <MapView vessels={live.vessels} selected={selected} onSelect={setSelected} height={540} />
        <p className="muted small">
          Colours show Colombo port-call status. Faded markers have a stale position. Dashed zones are approximate, not surveyed port limits.
          {s?.window_note ? ` ${s.window_note}` : ""}
        </p>
      </section>

      <section aria-labelledby="h-calls" className="card">
        <h2 id="h-calls">Colombo port calls</h2>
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
