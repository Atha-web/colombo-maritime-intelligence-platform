import { STATUS_COLORS, TRANSIT_COLOR } from "@/lib/format";

const LABEL_CLASS: Record<string, string> = {
  "AIS REPORTED": "ais",
  "INFERRED FROM AIS": "inferred",
  "PLATFORM ESTIMATE": "estimate",
  "OFFICIAL PORT DATA": "official",
  "DEMO DATA": "demo",
};

const LABEL_HELP: Record<string, string> = {
  "AIS REPORTED": "Reported by the vessel's AIS transponder; not verified.",
  "INFERRED FROM AIS": "Derived by this platform from AIS positions and approximate geofences; not an official port event.",
  "PLATFORM ESTIMATE": "A prediction calculated by this platform; not an official time.",
  "OFFICIAL PORT DATA": "From an authorised port or terminal schedule.",
  "DEMO DATA": "Synthetic demonstration data. No vessel shown is real.",
};

/** Provenance label required by the PRD: every time or position says where it came from. */
export function LabelChip({ label }: { label: string }) {
  return (
    <span className={`chip ${LABEL_CLASS[label] ?? "ais"}`} title={LABEL_HELP[label] ?? label}>
      {label}
    </span>
  );
}

export function StatusBadge({ status, label }: { status: string | null | undefined; label?: string }) {
  const color = (status && STATUS_COLORS[status]) || TRANSIT_COLOR;
  return (
    <span className="status">
      <span className="dot" style={{ background: color }} aria-hidden="true" />
      {label ?? status ?? "Transiting"}
    </span>
  );
}
