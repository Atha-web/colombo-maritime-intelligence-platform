import type { ReactNode } from "react";
import { fmtAge } from "@/lib/format";

type IconName = "inbound" | "anchor" | "berth" | "depart" | "done" | "ship" | "dash" | "calendar" | "chart" | "pulse" | "grid";

const PATHS: Record<IconName, string> = {
  inbound: "M12 3v12m0 0-4-4m4 4 4-4M5 21h14",
  anchor: "M12 3a2 2 0 1 0 0 4 2 2 0 0 0 0-4Zm0 4v14M7 11h10M4 15c1 3.5 4 6 8 6s7-2.5 8-6",
  berth: "M3 20h18M5 20V9l7-5 7 5v11M9 20v-6h6v6",
  depart: "M12 21V9m0 0-4 4m4-4 4 4M5 3h14",
  done: "M5 12.5 10 17.5 19 7",
  ship: "M12 3v11M7 8h10M4 15c1.5 3.5 4.5 5 8 5s6.5-1.5 8-5l-3 .5H7L4 15Z",
  dash: "M4 13h6V4H4v9Zm10 7h6V4h-6v16ZM4 20h6v-3H4v3Z",
  calendar: "M4 7h16M8 3v4m8-4v4M5 5h14a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1Z",
  chart: "M4 20V10m6 10V4m6 16v-7m4 7H3",
  pulse: "M3 12h4l2-6 4 12 2-6h6",
  grid: "M4 4h7v7H4V4Zm9 0h7v7h-7V4ZM4 13h7v7H4v-7Zm9 0h7v7h-7v-7Z",
};

export function Icon({ name, size = 20 }: { name: IconName; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8"
         strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={PATHS[name]} />
    </svg>
  );
}

export function PageHeader({ title, subtitle, fresh }: { title: string; subtitle?: string; fresh?: ReactNode }) {
  return (
    <div className="page-head">
      <div>
        <h1>{title}</h1>
        {subtitle && <p>{subtitle}</p>}
      </div>
      {fresh}
    </div>
  );
}

/** "Updated 2 min ago" pill: colours the dot by data age so stale data is obvious (PRD: counts identify their window). */
export function Freshness({ ageSeconds, label = "Latest position" }: { ageSeconds: number | null | undefined; label?: string }) {
  const known = ageSeconds !== null && ageSeconds !== undefined;
  const mins = known ? ageSeconds / 60 : 0;
  const color = !known ? "#94a3b8" : mins < 15 ? "var(--ok)" : mins < 120 ? "var(--warn)" : "var(--danger)";
  return (
    <span className="fresh" role="status">
      <span className="dot" style={{ background: color }} aria-hidden="true" />
      {known ? `${label} ${fmtAge(mins)}` : `${label}: no data yet`}
    </span>
  );
}

export function Kpi({ icon, value, label, href }: { icon: IconName; value: ReactNode; label: string; href?: string }) {
  const body = (
    <>
      <span className="ico"><Icon name={icon} /></span>
      <span><span className="value mono">{value}</span><span className="label" style={{ display: "block" }}>{label}</span></span>
    </>
  );
  return href ? <a className="kpi" href={href}>{body}</a> : <div className="kpi">{body}</div>;
}

export function DelayPill({ minutes, projected }: { minutes: number | null | undefined; projected?: boolean }) {
  if (minutes === null || minutes === undefined) return null;
  const abs = Math.abs(minutes);
  const span = abs >= 60 ? `${Math.floor(abs / 60)} h ${abs % 60} min` : `${abs} min`;
  const [cls, text] = abs <= 15 ? ["ontime", "On time"] : minutes > 0 ? ["late", `${span} late`] : ["early", `${span} early`];
  return <span className={`pill ${cls}`}>{text}{projected ? " (projected)" : ""}</span>;
}
