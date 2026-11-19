import Link from "next/link";
import { fmtNum, fmtRelative, fmtTime } from "@/lib/format";
import type { PortCall } from "@/lib/types";
import { LabelChip, StatusBadge } from "./Chips";
import { ActualCell, EstimateCell } from "./EstimateCell";

export type TableKind = "arrivals" | "anchorage" | "berths" | "departures" | "schedule";

type Col = { header: string; cell: (c: PortCall) => React.ReactNode };

const vesselCol: Col = {
  header: "Vessel",
  cell: (c) => (
    <>
      <Link className="vessel-link" href={`/vessel/${c.vessel.imo ?? c.vessel.mmsi}`}>{c.vessel.name}</Link>{" "}
      {c.vessel.is_simulated && <LabelChip label="DEMO DATA" />}
      <span className="sub">{c.vessel.category_label} · {c.vessel.imo ? `IMO ${c.vessel.imo}` : `MMSI ${c.vessel.mmsi}`}</span>
    </>
  ),
};
const statusCol: Col = { header: "Status", cell: (c) => <StatusBadge status={c.status} label={c.status_label} /> };
const reportedEta: Col = {
  header: "Reported ETA",
  cell: (c) => c.eta_reported
    ? <><span className="mono">{fmtTime(c.eta_reported)}</span> {c.eta_reported_label && <LabelChip label={c.eta_reported_label} />}</>
    : <span className="muted">—</span>,
};
const predictedEta: Col = { header: "Predicted arrival", cell: (c) => c.arrival_actual && !c.eta ? <ActualCell at={c.arrival_actual} /> : <EstimateCell est={c.eta} confidence={c.confidence} /> };
const distance: Col = { header: "Distance", cell: (c) => <span className="mono">{c.distance_nm != null ? `${fmtNum(c.distance_nm, 0)} nm` : "—"}</span> };
const berthEst: Col = { header: "Predicted berthing", cell: (c) => c.berth_actual ? <ActualCell at={c.berth_actual} /> : <EstimateCell est={c.berth} /> };
const depEst: Col = { header: "Predicted departure", cell: (c) => c.departure_actual ? <ActualCell at={c.departure_actual} /> : <EstimateCell est={c.departure} /> };
const terminal: Col = {
  header: "Terminal / berth",
  cell: (c) => c.terminal_name || c.berth_code
    ? <>{c.terminal_name ?? ""}{c.berth_code ? ` ${c.berth_code}` : ""} {c.official && <LabelChip label="OFFICIAL PORT DATA" />}</>
    : <span className="muted small">Not available (needs authorised terminal data)</span>,
};

const COLUMNS: Record<TableKind, Col[]> = {
  arrivals: [vesselCol, statusCol, distance, reportedEta, predictedEta, berthEst],
  anchorage: [vesselCol, { header: "At anchorage since", cell: (c) => <ActualCell at={c.anchorage_entry_actual} /> }, berthEst, depEst],
  berths: [vesselCol, { header: "Alongside since", cell: (c) => <ActualCell at={c.berth_actual} /> }, terminal, depEst],
  departures: [vesselCol, statusCol, depEst, { header: "Left berth", cell: (c) => <ActualCell at={c.departure_actual} /> }],
  schedule: [vesselCol, statusCol, reportedEta, predictedEta, berthEst, depEst, terminal],
};

const EMPTY: Record<TableKind, string> = {
  arrivals: "No inbound vessels are currently tracked.",
  anchorage: "No vessels are currently detected at the anchorage.",
  berths: "No vessels are currently detected alongside.",
  departures: "No departures are currently predicted or recent.",
  schedule: "No port calls match these filters.",
};

export function CallsTable({
  kind, calls, selected, onSelect,
}: { kind: TableKind; calls: PortCall[]; selected?: string | null; onSelect?: (mmsi: string) => void }) {
  const cols = COLUMNS[kind];
  if (calls.length === 0) return <p className="empty">{EMPTY[kind]}</p>;
  return (
    <div className="table-wrap">
      <table>
        <caption>
          Predicted times are PLATFORM ESTIMATES (EST); actual times are INFERRED FROM AIS. Times are Sri Lanka Standard Time.
        </caption>
        <thead>
          <tr>{cols.map((c) => <th key={c.header} scope="col">{c.header}</th>)}</tr>
        </thead>
        <tbody>
          {calls.map((call) => (
            <tr key={call.id} className={selected === call.vessel.mmsi ? "selected" : undefined}
                onClick={() => onSelect?.(call.vessel.mmsi)}>
              {cols.map((c) => <td key={c.header}>{c.cell(call)}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
      <p className="muted small">Updated {fmtRelative(calls[0]?.updated_at)}.</p>
    </div>
  );
}
