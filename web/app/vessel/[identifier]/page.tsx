"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useMemo } from "react";
import { LabelChip, StatusBadge } from "@/components/Chips";
import { ActualCell, BerthCell, EstimateCell } from "@/components/EstimateCell";
import MapView from "@/components/MapView";
import { Timeline } from "@/components/Timeline";
import { ApiError, api } from "@/lib/api";
import { fmtAge, fmtLatLon, fmtNum, fmtRelative, fmtTime } from "@/lib/format";
import type { EtaResult, MapVessel, VesselDetail } from "@/lib/types";
import { usePolling } from "@/lib/usePolling";

function asMapVessel(v: VesselDetail): MapVessel | null {
  const p = v.position;
  if (!p) return null;
  return {
    imo: v.imo, mmsi: v.mmsi, name: v.name, category: v.category, lat: p.lat, lon: p.lon, sog: p.sog, cog: p.cog, heading: p.heading,
    destination: v.destination, observed_at: p.observed_at, stale: p.stale, colombo_bound: v.colombo_bound, lk_port: v.lk_port,
    call_status: v.port_call && !["departed", "cancelled"].includes(v.port_call.status) ? v.port_call.status : null,
  };
}

const isEta = (e: VesselDetail["eta"]): e is EtaResult => !!e && "method" in e;

export default function VesselPage() {
  const { identifier } = useParams<{ identifier: string }>();
  const id = decodeURIComponent(identifier);
  const vessel = usePolling((s) => api.vessel(id, s), 15000, [id]);
  const track = usePolling((s) => api.track(id, 72, s), 60000, [id]);
  const v = vessel.data;
  const mapVessel = useMemo(() => (v ? asMapVessel(v) : null), [v]);

  useEffect(() => { if (v) document.title = `${v.name} · Colombo Maritime Intelligence`; }, [v]);

  if (vessel.error && !v) {
    const notFound = /not found/i.test(vessel.error);
    return (
      <div className="card stack" role="alert">
        <h1>{notFound ? "Vessel not found" : "Could not load this vessel"}</h1>
        <p>{vessel.error}</p>
        {notFound && <p className="muted">Only commercial vessels seen by the active data feed can be shown. Check the spelling or try the IMO or MMSI number.</p>}
        <p><Link href="/">← Back to the dashboard</Link></p>
      </div>
    );
  }
  if (!v) return <p className="empty">Loading vessel…</p>;

  const call = v.port_call;
  const pos = v.position;
  const eta = isEta(v.eta) ? v.eta : null;
  const diffH = call?.eta?.at && v.reported_eta ? (new Date(call.eta.at).getTime() - new Date(v.reported_eta).getTime()) / 3.6e6 : null;
  const closed = call && ["departed", "cancelled"].includes(call.status);

  return (
    <div className="stack" style={{ gap: 16 }}>
      <div>
        <p className="small" style={{ margin: "0 0 6px" }}><Link href="/">← Dashboard</Link></p>
        <div className="row">
          <h1>{v.name}</h1>
          {call && <StatusBadge status={closed ? undefined : call.status} label={`Colombo: ${call.status_label}`} />}
        </div>
        <p className="muted" style={{ margin: "4px 0 0" }}>
          {v.category_label} · {v.imo ? `IMO ${v.imo}` : "IMO not reported"} · MMSI {v.mmsi}{v.callsign ? ` · call sign ${v.callsign}` : ""}
        </p>
      </div>

      {vessel.error && <p className="notice error" role="alert">Showing the last loaded data. {vessel.error}</p>}
      {pos?.stale && (
        <p className="notice warn" role="status">
          <span className="chip stale">STALE</span> The last position is {fmtAge(pos.age_minutes)}. The vessel may have moved or be out of coverage;
          estimates are calculated from that old position.
        </p>
      )}

      <div className="split">
        <section className="card" aria-labelledby="h-map">
          <h2 id="h-map">Location &amp; track</h2>
          {mapVessel
            ? <MapView vessels={[mapVessel]} track={track.data?.points} fit height={430} selected={v.mmsi} />
            : <p className="empty">No position has been received for this vessel yet.</p>}
          <p className="muted small">
            {track.data ? `${track.data.count} stored positions over the last ${track.data.hours} h. ` : ""}
            {track.data?.note}
          </p>
        </section>

        <section className="card" aria-labelledby="h-pos">
          <div className="spread"><h2 id="h-pos">Position</h2>{pos && <LabelChip label={pos.label} />}</div>
          {pos ? (
            <dl className="facts">
              <dt>Coordinates</dt><dd className="mono">{fmtLatLon(pos.lat, pos.lon)}</dd>
              <dt>Speed</dt><dd className="mono">{fmtNum(pos.sog, 1, " kn")}</dd>
              <dt>Course</dt><dd className="mono">{fmtNum(pos.cog, 0, "°")}{pos.heading != null ? ` (heading ${pos.heading}°)` : ""}</dd>
              <dt>Nav. status</dt><dd>{pos.nav_status_label ?? "—"}</dd>
              <dt>Observed</dt><dd>{fmtTime(pos.observed_at)} <span className="muted">({fmtAge(pos.age_minutes)})</span></dd>
              <dt>Received</dt><dd>{fmtTime(pos.received_at)}</dd>
              <dt>Source</dt><dd>{pos.source ?? "—"}</dd>
              {call?.distance_nm != null && <><dt>To Colombo</dt><dd className="mono">{fmtNum(call.distance_nm, 0, " nm")} (sea route, approx.)</dd></>}
            </dl>
          ) : <p className="empty">No position yet.</p>}
          <h3 style={{ marginTop: 16 }}>Voyage <LabelChip label="AIS REPORTED" /></h3>
          <dl className="facts">
            <dt>Destination</dt><dd>{v.destination ?? "not reported"} <span className="muted small">(free text, unverified)</span></dd>
            <dt>Sri Lanka port</dt><dd>{v.lk_port ?? "none in destination"}{v.lk_port && !v.colombo_bound ? <span className="muted small"> — not Colombo, so no Colombo estimate is shown</span> : null}</dd>
            <dt>Colombo-bound</dt><dd>{v.colombo_bound ? "Yes" : "No"}{v.colombo_bound_basis ? <span className="muted small"> — {v.colombo_bound_basis}</span> : null}</dd>
            <dt>Reported ETA</dt><dd>{v.reported_eta ? `${fmtTime(v.reported_eta)} (${fmtRelative(v.reported_eta)})` : "not reported"}</dd>
          </dl>
          <h3 style={{ marginTop: 16 }}>Particulars</h3>
          <dl className="facts">
            <dt>AIS ship type</dt><dd>{v.ship_type ?? "—"}</dd>
            <dt>Length / beam</dt><dd>{v.length_m ? `${fmtNum(v.length_m, 0)} m` : "—"} / {v.beam_m ? `${fmtNum(v.beam_m, 0)} m` : "—"}</dd>
            <dt>Draught</dt><dd>{v.draught_m ? `${fmtNum(v.draught_m, 1)} m` : "—"}</dd>
          </dl>
        </section>
      </div>

      <div className="split">
        <section className="card" aria-labelledby="h-out">
          <h2 id="h-out">Colombo arrival, berth &amp; departure</h2>
          {call ? (
            <>
              <div className="table-wrap">
                <table>
                  <thead><tr><th scope="col">Milestone</th><th scope="col">Time (SLST)</th></tr></thead>
                  <tbody>
                    <tr><td>Reported ETA {call.eta_reported_label && <LabelChip label={call.eta_reported_label} />}</td>
                      <td>{call.eta_reported ? <span className="mono">{fmtTime(call.eta_reported)}</span> : <span className="muted">—</span>}</td></tr>
                    <tr><td>Arrival at port limits</td>
                      <td>{call.arrival_actual ? <ActualCell at={call.arrival_actual} /> : <EstimateCell est={call.eta} confidence={call.confidence} />}</td></tr>
                    <tr><td>Alongside (berthing)</td>
                      <td>{call.berth_actual ? <ActualCell at={call.berth_actual} /> : <BerthCell call={call} />}</td></tr>
                    <tr><td>Departure from berth</td>
                      <td>{call.departure_actual ? <ActualCell at={call.departure_actual} /> : <EstimateCell est={call.departure} />}</td></tr>
                  </tbody>
                </table>
              </div>
              {diffH !== null && (
                <p className="small">
                  Platform estimate is <strong>{Math.abs(diffH).toFixed(1)} h {diffH >= 0 ? "later" : "earlier"}</strong> than the vessel&apos;s reported ETA.
                </p>
              )}
              {call.prediction_method && <p className="muted small">Method: {call.prediction_method}. Confidence: <strong>{call.confidence ?? "n/a"}</strong>. {call.terminal_name ? `Terminal: ${call.terminal_name}${call.berth_code ? ` ${call.berth_code}` : ""}.` : "Terminal and berth are not available without authorised terminal data."}</p>}
              {call.confidence === "low" && (
                <p className="notice small">
                  Berthing and departure times use generic average durations, not measured Colombo history, so treat them as rough guides only.
                </p>
              )}
            </>
          ) : (
            <p className="empty">
              {v.colombo_bound ? "A Colombo port call will appear once the vessel is tracked inbound." : "This vessel has no Colombo destination or port call on record, so no Colombo estimate is shown."}
            </p>
          )}
          {eta && <EtaDetail eta={eta} />}
          {v.eta && !isEta(v.eta) && <p className="muted small">{v.eta.reason}</p>}
        </section>

        <section className="card" aria-labelledby="h-tl">
          <h2 id="h-tl">Port-call timeline</h2>
          {call?.timeline ? <Timeline stages={call.timeline} /> : <p className="empty">No port call to show.</p>}
        </section>
      </div>

      {call?.events && call.events.length > 0 && (
        <section className="card" aria-labelledby="h-ev">
          <h2 id="h-ev">Event log &amp; provenance</h2>
          <div className="table-wrap">
            <table>
              <thead><tr><th scope="col">Event</th><th scope="col">Event time</th><th scope="col">Recorded</th><th scope="col">Basis</th><th scope="col">Confidence</th></tr></thead>
              <tbody>
                {call.events.map((e) => (
                  <tr key={e.event_type}>
                    <td>{e.event_type.replace(/_/g, " ")}</td>
                    <td className="mono">{fmtTime(e.event_at)}</td>
                    <td className="mono">{fmtTime(e.ingested_at)}</td>
                    <td><LabelChip label={e.label} /> <span className="sub">{e.detail}</span></td>
                    <td>{e.confidence}</td>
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

function EtaDetail({ eta }: { eta: EtaResult }) {
  return (
    <details style={{ marginTop: 12 }}>
      <summary>How the arrival estimate is calculated</summary>
      {eta.available ? (
        <dl className="facts small" style={{ marginTop: 8 }}>
          <dt>Method</dt><dd>{eta.method}</dd>
          <dt>Distance</dt><dd className="mono">{fmtNum(eta.distance_nm, 0, " nm")} along an approximate sea route</dd>
          <dt>Speed used</dt><dd className="mono">{fmtNum(eta.speed_kn_used, 1, " kn")} (from {eta.speed_samples} recent reports)</dd>
          <dt>Calculated</dt><dd>{fmtTime(eta.generated_at)} from the position observed {fmtTime(eta.position_at)}</dd>
          <dt>Confidence</dt><dd>{eta.confidence}</dd>
        </dl>
      ) : <p className="small">{eta.reason}</p>}
      <p className="muted small">{eta.disclaimer}</p>
    </details>
  );
}
