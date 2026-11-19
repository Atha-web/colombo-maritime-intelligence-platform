"use client";

import { useState } from "react";
import { CallsTable } from "@/components/CallsTable";
import { PageHeader } from "@/components/ui";
import { api } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";

const STATUSES = [["", "All"], ["expected", "Expected"], ["approaching", "Approaching"], ["anchorage", "At anchorage"], ["berthed", "At berth"], ["departing", "Departing"], ["departed", "Departed (24 h)"]];
const CATEGORIES = [["", "Any type"], ["cargo", "Cargo"], ["tanker", "Tanker"], ["passenger", "Passenger"], ["other", "Other commercial"]];

export default function SchedulePage() {
  const [status, setStatus] = useState("");
  const [category, setCategory] = useState("");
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
    </div>
  );
}
