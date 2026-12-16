"use client";

import { useState } from "react";
import { Freshness, Kpi, PageHeader } from "@/components/ui";
import { api } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";

const KIND: Record<string, string> = { eta: "Arrival", berth: "Berthing", departure: "Departure" };

export default function AnalyticsPage() {
  const [days, setDays] = useState(7);
  const a = usePolling((s) => api.analytics(days, s), 60000, [days]);
  const d = a.data;
  const peak = Math.max(1, ...(d?.daily.map((x) => Math.max(x.arrivals, x.departures)) ?? [1]));
  const total = (k: "arrivals" | "departures") => d?.daily.reduce((n, x) => n + x[k], 0) ?? 0;
  const delay = d?.schedule_delay.median_hours;

  return (
    <div className="stack" style={{ gap: 18 }}>
      <PageHeader title="Analytics" subtitle="Traffic, waiting and berth times, and how accurate the predictions have been."
                  fresh={<Freshness ageSeconds={d?.data_age_seconds} />} />
      {a.error && <p className="notice error" role="alert">{a.error}</p>}

      <section className="kpis" aria-label="Summary">
        <Kpi icon="inbound" value={d ? total("arrivals") : "–"} label={`Arrivals, last ${days} days`} />
        <Kpi icon="depart" value={d ? total("departures") : "–"} label={`Departures, last ${days} days`} />
        <Kpi icon="berth" value={d?.status_counts.berthed ?? 0} label="Currently at berth" />
        <Kpi icon="chart" value={delay != null ? `${delay > 0 ? "+" : ""}${delay} h` : "–"}
             label={`Median delay vs SLPA schedule (${d?.schedule_delay.samples ?? 0} calls)`} />
      </section>

      <section className="card" aria-labelledby="h-traffic">
        <div className="card-head">
          <h2 id="h-traffic">Daily traffic</h2>
          <div className="filters" style={{ margin: 0 }}>
            <div className="group" role="group" aria-label="Period">
              {[7, 14, 30].map((n) => <button key={n} aria-pressed={days === n} onClick={() => setDays(n)}>{n} days</button>)}
            </div>
          </div>
        </div>
        {!d ? <p className="empty">Loading…</p> : total("arrivals") + total("departures") === 0 ? (
          <p className="empty">No arrivals or departures have been recorded in this period yet.</p>
        ) : (
          <>
            <div className="bars" role="img" aria-label={`Arrivals and departures per day over the last ${days} days`}>
              {d.daily.map((x) => (
                <div className="bar-col" key={x.date}>
                  <div className="bar-stack">
                    <span className="bar a" style={{ height: `${(x.arrivals / peak) * 100}%` }} title={`${x.arrivals} arrivals`} />
                    <span className="bar d" style={{ height: `${(x.departures / peak) * 100}%` }} title={`${x.departures} departures`} />
                  </div>
                  <span className="small mono">{x.arrivals}/{x.departures}</span>
                  <span className="small muted">{x.date.slice(5)}</span>
                </div>
              ))}
            </div>
            <div className="legend-inline" style={{ marginTop: 10 }}>
              <span><i style={{ background: "var(--accent)" }} />Arrivals</span><span><i style={{ background: "#9fb4ca" }} />Departures</span>
            </div>
          </>
        )}
        {/* Tabular alternative to the chart (WCAG, PDF NFR-22). */}
        {d && (
          <details style={{ marginTop: 12 }}>
            <summary className="small">View as table</summary>
            <div className="table-wrap"><table>
              <thead><tr><th scope="col">Date</th><th scope="col">Arrivals</th><th scope="col">Departures</th></tr></thead>
              <tbody>{d.daily.map((x) => <tr key={x.date}><td>{x.date}</td><td className="mono">{x.arrivals}</td><td className="mono">{x.departures}</td></tr>)}</tbody>
            </table></div>
          </details>
        )}
      </section>

      <div className="pair">
        <section className="card" aria-labelledby="h-dur">
          <h2 id="h-dur">Waiting and berth times</h2>
          {!d ? <p className="empty">Loading…</p> : d.durations.length === 0 ? (
            <p className="empty">No completed calls yet. Medians appear after enough vessels have arrived, berthed and left.</p>
          ) : (
            <div className="table-wrap"><table>
              <thead><tr><th scope="col">Type</th><th scope="col">Wait to berth</th><th scope="col">Time alongside</th></tr></thead>
              <tbody>{d.durations.map((x) => (
                <tr key={x.category}>
                  <td style={{ textTransform: "capitalize" }}>{x.category}</td>
                  <td className="mono">{x.wait.median_hours != null ? `${x.wait.median_hours} h` : "—"}<span className="sub">n = {x.wait.samples}</span></td>
                  <td className="mono">{x.stay.median_hours != null ? `${x.stay.median_hours} h` : "—"}<span className="sub">n = {x.stay.samples}</span></td>
                </tr>))}</tbody>
            </table></div>
          )}
        </section>

        <section className="card" aria-labelledby="h-acc">
          <h2 id="h-acc">Prediction accuracy</h2>
          {!d ? <p className="empty">Loading…</p> : d.accuracy.calls_evaluated === 0 ? (
            <p className="empty">Accuracy can be measured once predicted events have actually happened.</p>
          ) : (
            <div className="table-wrap"><table>
              <caption>Based on {d.accuracy.calls_evaluated} completed calls. Errors in hours.</caption>
              <thead><tr><th scope="col">Prediction</th><th scope="col">Made</th><th scope="col">n</th><th scope="col">Mean error</th><th scope="col">Bias</th></tr></thead>
              <tbody>{Object.entries(d.accuracy.kinds).flatMap(([k, rows]) => rows.map((r) => (
                <tr key={k + r.horizon}><td>{KIND[k] ?? k}</td><td>{r.horizon}</td><td className="mono">{r.samples}</td>
                  <td className="mono">{r.mae_hours} h</td><td className="mono">{r.bias_hours > 0 ? "+" : ""}{r.bias_hours} h</td></tr>
              )))}</tbody>
            </table></div>
          )}
        </section>
      </div>
      {d && <p className="muted small">{d.limitations}</p>}
    </div>
  );
}
