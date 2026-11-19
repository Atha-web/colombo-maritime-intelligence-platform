"use client";

import { PageHeader } from "@/components/ui";
import { api } from "@/lib/api";
import { fmtRelative, fmtTime } from "@/lib/format";
import { usePolling } from "@/lib/usePolling";

const REASON_TEXT: Record<string, string> = {
  duplicate_or_old: "Duplicate or older than the stored position",
  unusable_message: "Unusable message (no MMSI, position not available, or unused type)",
  unparseable_json: "Unreadable message",
  invalid_mmsi: "Invalid MMSI",
  invalid_coordinates: "Invalid coordinates",
  bad_timestamp: "Timestamp missing or in the future",
};

const STATUS_TEXT: Record<string, string> = {
  connected: "Connected", degraded: "Degraded", connecting: "Connecting", not_configured: "Not configured",
};

export default function StatusPage() {
  const sources = usePolling((s) => api.sources(s), 15000);
  const meta = usePolling((s) => api.meta(s), 60000);
  const acc = usePolling((s) => api.accuracy(s), 60000);
  const model = usePolling((s) => api.model(s), 60000);

  return (
    <div className="stack" style={{ gap: 18 }}>
      <PageHeader title="Data status" subtitle="Feed health, the prediction model, and how to read the labels on this site." />

      <section className="card" aria-labelledby="h-src">
        <h2 id="h-src">Data sources</h2>
        {meta.data && <p className="muted">{meta.data.feed_description}</p>}
        {sources.error && <p className="notice error" role="alert">{sources.error}</p>}
        <div className="table-wrap">
          <table>
            <thead><tr><th scope="col">Source</th><th scope="col">Status</th><th scope="col">Last record</th><th scope="col">Received</th><th scope="col">Rejected</th></tr></thead>
            <tbody>
              {(sources.data?.sources ?? []).map((s) => (
                <tr key={s.name}>
                  <td>{s.name}<span className="sub">{s.kind.replace(/_/g, " ")}</span></td>
                  <td>
                    <span className="status">
                      <span className="dot" style={{ background: s.status === "connected" ? "var(--ok)" : s.status === "degraded" ? "var(--danger)" : "var(--warn)" }} />
                      {STATUS_TEXT[s.status] ?? s.status}
                    </span>
                    {s.recent_error && <span className="sub">Recent connection problem (details are in the operator logs)</span>}
                  </td>
                  <td>{s.last_record_at ? <>{fmtTime(s.last_record_at)} <span className="sub">{fmtRelative(s.last_record_at)}</span></> : "—"}</td>
                  <td className="mono">{s.records_received.toLocaleString()}</td>
                  <td className="mono">
                    {s.records_rejected.toLocaleString()}
                    {Object.entries(s.reject_reasons ?? {}).sort((a, b) => b[1] - a[1]).map(([k, n]) => (
                      <span className="sub" key={k} style={{ fontFamily: "inherit" }}>{n.toLocaleString()} × {REASON_TEXT[k] ?? k}</span>
                    ))}
                    {s.records_rejected > 0 && Object.keys(s.reject_reasons ?? {}).length === 0 && (
                      <span className="sub" style={{ fontFamily: "inherit" }}>Reasons are recorded from now on</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {sources.data && sources.data.sources.length === 0 && <p className="empty">No data sources have reported yet.</p>}
        </div>
      </section>

      <section className="card" aria-labelledby="h-model">
        <h2 id="h-model">Arrival prediction model</h2>
        {!model.data ? <p className="empty">Loading…</p> : model.data.deployed ? (
          <dl className="facts">
            <dt>Model</dt><dd>{model.data.method}</dd>
            <dt>Trained</dt><dd>{fmtTime(model.data.trained_at)} on {model.data.calls} completed calls ({model.data.samples?.toLocaleString()} samples)</dd>
            <dt>Held-out error</dt>
            <dd className="mono">{model.data.metrics?.mae_model_h} h vs {model.data.metrics?.mae_baseline_h} h for the distance/speed baseline ({Math.round((model.data.metrics?.improvement ?? 0) * 100)}% better)</dd>
            <dt>Interval coverage</dt><dd className="mono">{Math.round((model.data.metrics?.interval_coverage ?? 0) * 100)}% (target about 80%)</dd>
          </dl>
        ) : (
          <>
            <p><strong>Distance/speed baseline in use.</strong> {model.data.completed_calls} of {model.data.required_calls} completed calls recorded.</p>
            <p className="muted small">{model.data.reason}</p>
          </>
        )}
      </section>

      <section className="card" aria-labelledby="h-acc">
        <h2 id="h-acc">Prediction accuracy</h2>
        {!acc.data ? <p className="empty">Loading…</p> : acc.data.calls_evaluated === 0 ? (
          <p className="muted">
            No completed port calls have been recorded yet, so accuracy cannot be measured. Once vessels have arrived, berthed and
            departed, this page compares each stored prediction with the time the event was later observed.
          </p>
        ) : (
          <div className="table-wrap">
            <table>
              <caption>Based on {acc.data.calls_evaluated} completed calls. Errors in hours.</caption>
              <thead><tr><th scope="col">Prediction</th><th scope="col">Made</th><th scope="col">Samples</th><th scope="col">Mean abs. error</th><th scope="col">Bias</th></tr></thead>
              <tbody>
                {Object.entries(acc.data.kinds).flatMap(([kind, rows]) => rows.map((r) => (
                  <tr key={kind + r.horizon}>
                    <td>{kind === "eta" ? "Arrival" : kind === "berth" ? "Berthing" : "Departure"}</td><td>{r.horizon}</td>
                    <td className="mono">{r.samples}</td><td className="mono">{r.mae_hours} h</td><td className="mono">{r.bias_hours > 0 ? "+" : ""}{r.bias_hours} h</td>
                  </tr>
                )))}
              </tbody>
            </table>
          </div>
        )}
        {acc.data && <p className="muted small">{acc.data.note}</p>}
      </section>

      <section className="card" aria-labelledby="h-how">
        <h2 id="h-how">How to read this site</h2>
        <ul>
          <li><strong>AIS REPORTED</strong> — position and voyage data broadcast by the vessel. Not verified.</li>
          <li><strong>INFERRED FROM AIS</strong> — events such as anchorage or berthing, derived here from positions and approximate geofences. Not official.</li>
          <li><strong>PLATFORM ESTIMATE</strong> — predicted times. Arrival uses distance and speed; berthing and departure add average waiting and stay durations until enough Colombo history exists.</li>
          <li><strong>OFFICIAL PORT DATA</strong> — only shown when an authorised port or terminal schedule has been imported.</li>
        </ul>
        <p className="muted small">Informational only. Not for navigation, dispatch or any safety-critical decision.</p>
      </section>
    </div>
  );
}
