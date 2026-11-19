"use client";

import { useState } from "react";
import { CallsTable } from "@/components/CallsTable";
import { api } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";

const STATUSES = [["", "All statuses"], ["expected", "Expected"], ["approaching", "Approaching"], ["anchorage", "At anchorage"], ["berthed", "At berth"], ["departing", "Departing"], ["departed", "Departed (24 h)"]];
const CATEGORIES = [["", "All vessel types"], ["cargo", "Cargo"], ["tanker", "Tanker"], ["passenger", "Passenger"], ["other", "Other commercial"]];

export default function SchedulePage() {
  const [status, setStatus] = useState("");
  const [category, setCategory] = useState("");
  const data = usePolling((s) => api.schedule({ status: status || undefined, category: category || undefined }, s), 30000, [status, category]);

  return (
    <div className="stack" style={{ gap: 16 }}>
      <div>
        <h1>Arrival schedule</h1>
        <p className="muted" style={{ margin: "4px 0 0" }}>
          Every Colombo call the platform is tracking, in chronological order, with reported, predicted and actual times kept separate.
        </p>
      </div>
      <section className="card" aria-label="Schedule">
        <div className="row" style={{ marginBottom: 12 }}>
          <label>
            <span className="sr-only">Filter by status</span>
            <select value={status} onChange={(e) => setStatus(e.target.value)} aria-label="Filter by status">
              {STATUSES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
            </select>
          </label>
          <label>
            <span className="sr-only">Filter by vessel type</span>
            <select value={category} onChange={(e) => setCategory(e.target.value)} aria-label="Filter by vessel type">
              {CATEGORIES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
            </select>
          </label>
          <span className="muted small" aria-live="polite">{data.data ? `${data.data.count} calls` : ""}</span>
        </div>
        {data.error && <p className="notice error" role="alert">{data.error}</p>}
        {data.loading && !data.data ? <p className="empty">Loading…</p> : <CallsTable kind="schedule" calls={data.data?.calls ?? []} />}
      </section>
    </div>
  );
}
