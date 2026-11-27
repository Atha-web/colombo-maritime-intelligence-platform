"use client";

import { StatusBadge } from "@/components/Chips";
import { DelayPill, Freshness, PageHeader } from "@/components/ui";
import { api } from "@/lib/api";
import { fmtRelative, fmtTime } from "@/lib/format";
import type { PortCall } from "@/lib/types";
import { usePolling } from "@/lib/usePolling";

function ShipRow({ c, mode }: { c: PortCall; mode: "alongside" | "queue" | "upcoming" }) {
  const when = mode === "alongside" ? c.berth_actual : mode === "queue" ? c.anchorage_entry_actual : c.berth_scheduled ?? c.berth?.at;
  const whenLabel = mode === "alongside" ? "Alongside since" : mode === "queue" ? "At anchorage since" : c.berth_scheduled ? "Scheduled berthing" : "Predicted berthing";
  return (
    <div className="ship-row">
      <div>
        <a className="vessel-link" href={`/vessel/${c.vessel.imo ?? c.vessel.mmsi}`}>{c.vessel.name}</a>
        <span className="muted small" style={{ display: "block" }}>
          {c.vessel.category_label}{mode !== "alongside" && c.terminal_name ? ` · ${c.terminal_name}` : ""}{c.berth_code ? ` · berth ${c.berth_code}` : ""}
        </span>
      </div>
      <div style={{ textAlign: "right" }}>
        <span className="small muted" style={{ display: "block" }}>{whenLabel}</span>
        <b className="mono">{when ? fmtTime(when) : "—"}</b>
        {when && <span className="small muted" style={{ display: "block" }}>{fmtRelative(when)}</span>}
        {mode === "upcoming" && c.berth_overdue && <span className="small muted" style={{ display: "block" }}>Overdue, awaiting confirmation</span>}
        <DelayPill minutes={c.berth_delay_minutes} projected={c.berth_delay_basis === "predicted"} />
      </div>
    </div>
  );
}

export default function BerthMonitor() {
  const bm = usePolling((s) => api.berthMonitor(s), 20000);
  const d = bm.data;
  const maxCount = Math.max(1, ...(d?.terminals.map((t) => t.count) ?? [1]));

  return (
    <div className="stack" style={{ gap: 18 }}>
      <PageHeader title="Berth monitor"
                  subtitle="Vessels alongside by terminal, the anchorage queue, and berthings coming up in the next 48 hours."
                  fresh={<Freshness ageSeconds={d?.data_age_seconds} />} />
      {bm.error && <p className="notice error" role="alert">{bm.error}</p>}
      <p className="notice warn">{d?.note ?? "Berthing times are inferred from AIS unless labelled OFFICIAL PORT DATA. Not an official berth allocation."}</p>

      <section aria-labelledby="h-terms">
        <h2 id="h-terms" style={{ marginBottom: 12 }}>Alongside{d ? ` (${d.alongside})` : ""}</h2>
        {!d ? <p className="empty">Loading…</p> : (
          <div className="terminals">
            {d.terminals.map((t) => (
              <article className="card terminal" key={t.name}>
                <div className="head"><h3>{t.name}</h3><span className="pill">{t.count} vessel{t.count === 1 ? "" : "s"}</span></div>
                <div className="occupancy" aria-hidden="true"><span style={{ width: `${(t.count / maxCount) * 100}%` }} /></div>
                {t.count === 0 && <p className="empty">No vessel detected alongside.</p>}
                {t.vessels.map((c) => <ShipRow key={c.id} c={c} mode="alongside" />)}
                {t.listed.length > 0 && <h4 className="small muted">On the berthing sheet (not confirmed by AIS)</h4>}
                {t.listed.map((s) => (
                  <div key={s.name} className="ship-row">
                    <div>
                      <strong>{s.name}</strong>
                      <span className="muted small" style={{ display: "block" }}>{s.berth_code ? `berth ${s.berth_code}` : "berth not listed"} · {s.source}</span>
                    </div>
                    <div style={{ textAlign: "right" }}>
                      <span className="small muted" style={{ display: "block" }}>{s.scheduled_berth ? "Scheduled berthing" : s.eta ? "Sheet arrival" : "Sheet status"}</span>
                      <b className="mono">{s.scheduled_berth ? fmtTime(s.scheduled_berth) : s.eta ? fmtTime(s.eta) : "AT BERTH"}</b>
                    </div>
                  </div>
                ))}
              </article>
            ))}
          </div>
        )}
      </section>

      <div className="pair">
        <section className="card" aria-labelledby="h-queue">
          <div className="card-head"><h2 id="h-queue">Anchorage queue{d ? ` (${d.at_anchorage})` : ""}</h2></div>
          {!d ? <p className="empty">Loading…</p> : d.anchorage.length === 0 ? <p className="empty">Nobody is waiting at the anchorage.</p> :
            d.anchorage.map((c) => <ShipRow key={c.id} c={c} mode="queue" />)}
        </section>
        <section className="card" aria-labelledby="h-up">
          <div className="card-head"><h2 id="h-up">Upcoming berthings (48 h)</h2></div>
          {!d ? <p className="empty">Loading…</p> : d.upcoming.length === 0 && (d.awaiting_ais?.length ?? 0) === 0 ? <p className="empty">No berthings are scheduled or predicted in the next 48 hours.</p> : (
            <>
              {d.upcoming.map((c) => (
                <div key={c.id}>
                  <ShipRow c={c} mode="upcoming" />
                  <div className="small muted" style={{ paddingBottom: 6 }}><StatusBadge status={c.status} label={c.status_label} /></div>
                </div>
              ))}
              {(d.awaiting_ais ?? []).map((s) => {
                const when = s.scheduled_berth ?? s.eta;
                return (
                  <div key={s.name} className="ship-row">
                    <div>
                      <strong>{s.name}</strong>
                      <span className="muted small" style={{ display: "block" }}>
                        Awaiting AIS{s.terminal_name ? ` · ${s.terminal_name}` : ""}{s.berth_code ? ` · berth ${s.berth_code}` : ""}{s.service ? ` · ${s.service}` : ""} · {s.label}
                      </span>
                    </div>
                    <div style={{ textAlign: "right" }}>
                      <span className="small muted" style={{ display: "block" }}>{s.scheduled_berth ? "Scheduled berthing" : "Scheduled arrival"}</span>
                      <b className="mono">{when ? fmtTime(when) : "—"}</b>
                      {when && <span className="small muted" style={{ display: "block" }}>{fmtRelative(when)}</span>}
                    </div>
                  </div>
                );
              })}
            </>
          )}
        </section>
      </div>
    </div>
  );
}
