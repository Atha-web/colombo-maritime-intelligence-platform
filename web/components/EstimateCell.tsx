import { fmtRange, fmtRelative, fmtTime } from "@/lib/format";
import type { Estimate } from "@/lib/types";

/** A predicted time with its uncertainty range, always marked as an estimate. */
export function EstimateCell({ est, confidence }: { est: Estimate | null; confidence?: string | null }) {
  if (!est?.at) return <span className="muted">—</span>;
  return (
    <span title={`${est.label}${est.basis ? ` — ${est.basis}` : ""}${confidence ? ` — confidence: ${confidence}` : ""}`}>
      <span className="mono">{fmtTime(est.at)}</span> <span className="chip estimate">EST</span>
      <span className="sub">
        {fmtRelative(est.at)}
        {est.lower && est.upper ? ` · range ${fmtRange(est.lower, est.upper, est.at)}` : ""}
      </span>
    </span>
  );
}

/** Predicted berthing, or why there is none. */
export function BerthCell({ call }: { call: { berth: Estimate | null; berth_overdue: boolean } }) {
  return call.berth_overdue ? <span className="muted small">Overdue, awaiting confirmation</span> : <EstimateCell est={call.berth} />;
}

export function ActualCell({ at, label = "INFERRED" }: { at: string | null; label?: string }) {
  if (!at) return <span className="muted">—</span>;
  return (
    <span>
      <span className="mono">{fmtTime(at)}</span> <span className="chip inferred">{label}</span>
      <span className="sub">{fmtRelative(at)}</span>
    </span>
  );
}
