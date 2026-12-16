"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import type { Meta } from "@/lib/types";
import { Icon } from "./ui";

const NAV: { href: string; label: string; icon: "dash" | "calendar" | "berth" | "chart" | "pulse" }[] = [
  { href: "/", label: "Dashboard", icon: "dash" },
  { href: "/schedule", label: "Arrivals", icon: "calendar" },
  { href: "/berths", label: "Berth monitor", icon: "berth" },
  { href: "/analytics", label: "Analytics", icon: "chart" },
  { href: "/status", label: "Data status", icon: "pulse" },
];

export function Header() {
  const path = usePathname();
  return (
    <header className="site-header">
      <div className="inner">
        <Link href="/" className="brand">
          <span className="mark"><Icon name="ship" size={20} /></span>
          <span>Colombo Maritime<small>Port intelligence</small></span>
        </Link>
        <nav className="nav" aria-label="Main">
          {NAV.map((n) => (
            <Link key={n.href} href={n.href} aria-current={(n.href === "/" ? path === "/" : path.startsWith(n.href)) ? "page" : undefined}>
              <Icon name={n.icon} size={16} />{n.label}
            </Link>
          ))}
        </nav>
      </div>
    </header>
  );
}

/** PRD FR-040: synthetic data is always visibly identified; the live feed is described honestly. */
export function FeedBanner() {
  const [meta, setMeta] = useState<Meta | null>(null);
  useEffect(() => {
    const c = new AbortController();
    api.meta(c.signal).then(setMeta).catch(() => undefined);
    return () => c.abort();
  }, []);
  if (!meta) return null;
  if (meta.feed_warning) {
    return <div className="banner" role="status"><div className="inner"><strong>No live data yet.</strong> {meta.feed_warning}</div></div>;
  }
  return null;
}

export function Footer() {
  const [meta, setMeta] = useState<Meta | null>(null);
  useEffect(() => {
    const c = new AbortController();
    api.meta(c.signal).then(setMeta).catch(() => undefined);
    return () => c.abort();
  }, []);
  return (
    <footer className="site-footer">
      <p><strong>Not for navigation.</strong> {meta?.disclaimer ?? "Informational only; AIS data and estimates may be delayed or wrong."}</p>
      <p>
        AIS positions are reported by vessels and are not verified. Port-call stages are inferred from AIS and approximate
        geofences unless labelled OFFICIAL PORT DATA. Predictions are PLATFORM ESTIMATES. Map &copy; OpenStreetMap contributors.
      </p>
    </footer>
  );
}
