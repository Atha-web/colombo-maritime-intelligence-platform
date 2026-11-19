// Display helpers. Times are shown in Sri Lanka Standard Time (UTC+5:30) because the port is the focus.

const TZ = "Asia/Colombo";
const dateTime = new Intl.DateTimeFormat("en-GB", {
  timeZone: TZ, day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", hour12: false,
});
const timeOnly = new Intl.DateTimeFormat("en-GB", { timeZone: TZ, hour: "2-digit", minute: "2-digit", hour12: false });
const dayKey = new Intl.DateTimeFormat("en-CA", { timeZone: TZ });

export function fmtTime(iso?: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "—" : `${dateTime.format(d).replace(",", "")} SLST`;
}

/** Compact range such as "14:20–19:05", adding the date only when it differs from the central estimate. */
export function fmtRange(lo?: string | null, hi?: string | null, center?: string | null): string {
  if (!lo || !hi) return "";
  const l = new Date(lo), h = new Date(hi);
  const c = center ? new Date(center) : l;
  const part = (d: Date) => (dayKey.format(d) === dayKey.format(c) ? timeOnly.format(d) : dateTime.format(d).replace(",", ""));
  return `${part(l)}–${part(h)}`;
}

export function fmtRelative(iso?: string | null, now: number = Date.now()): string {
  if (!iso) return "";
  const diffMin = Math.round((new Date(iso).getTime() - now) / 60000);
  const abs = Math.abs(diffMin);
  const text = abs < 1 ? "now" : abs < 60 ? `${abs} min` : abs < 48 * 60 ? `${Math.floor(abs / 60)} h ${abs % 60} min`
    : `${Math.round(abs / 1440)} days`;
  if (text === "now") return "now";
  return diffMin > 0 ? `in ${text}` : `${text} ago`;
}

export function fmtAge(minutes: number): string {
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${Math.round(minutes)} min ago`;
  if (minutes < 48 * 60) return `${Math.floor(minutes / 60)} h ${Math.round(minutes % 60)} min ago`;
  return `${Math.round(minutes / 1440)} days ago`;
}

export const fmtNum = (v: number | null | undefined, digits = 1, unit = ""): string =>
  v === null || v === undefined || Number.isNaN(v) ? "—" : `${v.toFixed(digits)}${unit}`;

export function fmtLatLon(lat: number, lon: number): string {
  const f = (v: number, p: string, n: string) => `${Math.abs(v).toFixed(4)}° ${v >= 0 ? p : n}`;
  return `${f(lat, "N", "S")}, ${f(lon, "E", "W")}`;
}

export const STATUS_COLORS: Record<string, string> = {
  expected: "#2563eb", approaching: "#0891b2", anchorage: "#d97706", berthed: "#16a34a", departing: "#9333ea",
  departed: "#64748b", cancelled: "#64748b",
};
export const TRANSIT_COLOR = "#64748b";
