"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import type { Meta } from "@/lib/types";

const NAV = [
  { href: "/", label: "Dashboard" },
  { href: "/schedule", label: "Arrival schedule" },
  { href: "/status", label: "Data status" },
];

export function Header() {
  const path = usePathname();
  return (
    <header className="site-header">
      <div className="inner">
        <Link href="/" className="brand">
          <svg width="26" height="26" viewBox="0 0 24 24" fill="none" aria-hidden="true">
            <path d="M12 3v11M7 8h10M4 15c1.5 3.5 4.5 5 8 5s6.5-1.5 8-5l-3 .5H7L4 15Z" stroke="#7fd0dc" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
          Colombo Maritime Intelligence
        </Link>
        <nav className="nav" aria-label="Main">
          {NAV.map((n) => (
            <Link key={n.href} href={n.href} aria-current={path === n.href ? "page" : undefined}>{n.label}</Link>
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
  if (meta.simulated) {
    return (
      <div className="banner" role="note">
        <div className="inner"><strong>DEMO DATA.</strong> {meta.feed_description} Connect a live AIS feed to see real vessels.</div>
      </div>
    );
  }
  if (meta.feed_mode === "none") {
    return <div className="banner" role="note"><div className="inner">{meta.feed_description}</div></div>;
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
