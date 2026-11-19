import { fmtRange, fmtRelative, fmtTime } from "@/lib/format";
import type { TimelineStage } from "@/lib/types";
import { LabelChip } from "./Chips";

const STATE_TEXT: Record<TimelineStage["state"], string> = {
  done: "Completed", current: "In progress", upcoming: "Upcoming", skipped: "Not used",
};

/** Port-call stages. Actual (inferred) and predicted (estimate) times are never mixed up. */
export function Timeline({ stages }: { stages: TimelineStage[] }) {
  return (
    <ol className="timeline" aria-label="Colombo port-call timeline">
      {stages.map((s) => (
        <li key={s.key} data-state={s.state} aria-current={s.state === "current" ? "step" : undefined}>
          <span className="node" aria-hidden="true" />
          <div className="title">
            {s.title} <span className="sr-only">({STATE_TEXT[s.state]})</span>
          </div>
          {s.actual && (
            <div className="time">
              {fmtTime(s.actual)} <span className="muted small">({fmtRelative(s.actual)})</span>{" "}
              {s.actual_label && <LabelChip label={s.actual_label} />}
            </div>
          )}
          {!s.actual && s.predicted?.at && (
            <div className="time">
              {fmtTime(s.predicted.at)} <span className="muted small">({fmtRelative(s.predicted.at)})</span>{" "}
              <LabelChip label={s.predicted.label} />
              {s.predicted.lower && s.predicted.upper && (
                <div className="muted small">Likely between {fmtRange(s.predicted.lower, s.predicted.upper, s.predicted.at)} SLST</div>
              )}
              {s.predicted.basis && <div className="muted small">{s.predicted.basis}</div>}
            </div>
          )}
          {!s.actual && !s.predicted?.at && s.state !== "skipped" && <div className="muted small">No time available yet</div>}
          {s.note && <div className="muted small">{s.note}</div>}
        </li>
      ))}
    </ol>
  );
}
