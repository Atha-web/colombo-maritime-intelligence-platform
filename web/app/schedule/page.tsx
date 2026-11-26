"use client";

import { useState } from "react";
import { CallsTable } from "@/components/CallsTable";
import { LabelChip } from "@/components/Chips";
import { PageHeader } from "@/components/ui";
import { fmtRelative, fmtTime } from "@/lib/format";
import { api } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";

const STATUSES = [["", "All"], ["expected", "Expected"], ["approaching", "Approaching"], ["anchorage", "At anchorage"], ["berthed", "At berth"], ["departing", "Departing"], ["departed", "Departed (24 h)"]];
const CATEGORIES = [["", "Any type"], ["cargo", "Cargo"], ["tanker", "Tanker"], ["passenger", "Passenger"], ["other", "Other commercial"]];

export default function SchedulePage() {
  const [status, setStatus] = useState("");
  const [category, setCategory] = useState("");
  const awaiting = usePolling((s) => api.scheduled(s), 60000);
  const data = usePolling((s) => api.schedule({ status: status || undefined, category: category || undefined }, s), 30000, [status, category]);

  return (
    <div className="stack" style={{ gap: 18 }}>
      <PageHeader title="Arrival schedule"
                  subtitle="Every Colombo call the platform is tracking, in chronological order, with reported, scheduled, predicted and actual times kept separate."
                  fresh={<span className="fresh" aria-live="polite">{data.data ? `${data.data.count} calls` : "Loading…"}</span>} />
      <section className="card" aria-label="Schedule">
        <div className="filters">
          <div className="group" role="group" aria-label="Filter by status">
            {STATUSES.map(([v, l]) => <button key={v} aria-pressed={status === v} onClick={() => setStatus(v)}>{l}</button>)}
          </div>
          <div className="group" role="group" aria-label="Filter by vessel type">
            {CATEGORIES.map(([v, l]) => <button key={v} aria-pressed={category === v} onClick={() => setCategory(v)}>{l}</button>)}
          </div>
        </div>
        {data.error && <p className="notice error" role="alert">{data.error}</p>}
        {data.loading && !data.data ? <p className="empty">Loading…</p> : <CallsTable kind="schedule" calls={data.data?.calls ?? []} />}
      </section>

      {(awaiting.data?.count ?? 0) > 0 && (
        <section className="card" aria-labelledby="h-await">
          <div className="card-head">
            <h2 id="h-await">On a berthing schedule, awaiting AIS ({awaiting.data!.count})</h2>
          </div>
          <p className="muted small" style={{ marginBottom: 10 }}>{awaiting.data!.note}</p>
          <div className="table-wrap">
            <table>
              <thead><tr><th scope="col">Vessel</th><th scope="col">Sheet ETA</th><th scope="col">Scheduled berthing</th><th scope="col">Berth</th><th scope="col">Service</th><th scope="col">Source</th></tr></thead>
              <tbody>
                {awaiting.data!.ships.map((x) => (
                  <tr key={x.name}>
                    <td><b>{x.name}</b><span className="sub">No AIS position yet · ref {x.reference ?? "—"}</span></td>
                    <td>{x.eta ? <><span className="mono">{fmtTime(x.eta)}</span><span className="sub">{fmtRelative(x.eta)}</span></> : "—"}</td>
                    <td>{!x.eta && !x.scheduled_berth ? "Listed AT BERTH" : x.scheduled_berth ? <><span className="mono">{fmtTime(x.scheduled_berth)}</span><span className="sub">{fmtRelative(x.scheduled_berth)}</span></> : "—"}</td>
                    <td>{x.berth_code ?? "—"}{x.terminal_name && <span className="sub">{x.terminal_name}</span>}</td>
                    <td>{x.service ?? "—"}</td>
                    <td><LabelChip label={x.label} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </div>
  );
}
