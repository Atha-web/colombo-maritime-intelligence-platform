import { describe, expect, it, vi } from "vitest";
import { boundsOf, circleRing, COLOMBO, FALLBACK_STYLE, fallBackIfStyleFails, inboundShips, isColomboShip, vesselFeatures } from "./map";
import type { MapVessel } from "./types";

const ship = (over: Partial<MapVessel>): MapVessel => ({
  imo: null, mmsi: "1", name: "A", category: "cargo", lat: 10, lon: 70, sog: 12, cog: 90, heading: null,
  destination: null, observed_at: "2026-11-26T00:00:00Z", stale: false, colombo_bound: false, call_status: null, ...over,
});

describe("map helpers", () => {
  it("picks Colombo and inbound ships", () => {
    const list = [ship({ mmsi: "other" }), ship({ mmsi: "bound", colombo_bound: true }),
      ship({ mmsi: "berthed", colombo_bound: true, call_status: "berthed" }), ship({ mmsi: "due", call_status: "expected" })];
    expect(list.filter(isColomboShip).map((v) => v.mmsi)).toEqual(["bound", "berthed", "due"]);
    expect(inboundShips(list).map((v) => v.mmsi)).toEqual(["bound", "due"]);
  });

  it("writes GeoJSON as lon, lat and marks the selected, stopped and stale ship", () => {
    const [f] = vesselFeatures([ship({ sog: 0, stale: true })], "1").features;
    expect(f.geometry.coordinates).toEqual([70, 10]);
    expect(f.properties).toMatchObject({ rotation: 0, opacity: 0.45, selected: true, order: 2 });
    expect(f.properties?.icon).toMatch(/^dot-/);
  });

  it("frames points and draws a closed circle of the right size", () => {
    expect(boundsOf([])).toBeNull();
    expect(boundsOf([[80, 5], [70, 9]])).toEqual([[70, 5], [80, 9]]);
    const ring = circleRing(COLOMBO, 60);
    expect(ring[0]).toEqual(ring[ring.length - 1]);
    expect(Math.max(...ring.map((p) => p[1])) - COLOMBO[1]).toBeCloseTo(1, 5); // 60 nm is one degree of latitude
  });
});

describe("map style fallback", () => {
  const fake = () => {
    const handlers: Record<string, () => void> = {};
    const styles: unknown[] = [];
    return {
      handlers, styles,
      once: (e: string, h: () => void) => { handlers[e] = h; }, on: (e: string, h: () => void) => { handlers[e] = h; },
      setStyle: (s: unknown) => { styles.push(s); },
    };
  };

  it("switches once when the style errors or never arrives", () => {
    vi.useFakeTimers();
    const errored = fake(), silent = fake(), notices: string[] = [];
    fallBackIfStyleFails(errored, () => notices.push("errored"), 1000);
    fallBackIfStyleFails(silent, () => notices.push("silent"), 1000);
    errored.handlers.error();
    errored.handlers.error();
    vi.advanceTimersByTime(1001);
    expect(notices).toEqual(["errored", "silent"]);
    expect(errored.styles).toEqual([FALLBACK_STYLE]);
    vi.useRealTimers();
  });

  it("keeps a style that arrived, whatever fails later", () => {
    vi.useFakeTimers();
    const ok = fake();
    fallBackIfStyleFails(ok, () => { throw new Error("must not fall back"); }, 1000);
    ok.handlers.styledata();
    ok.handlers.error();
    vi.advanceTimersByTime(5000);
    expect(ok.styles).toEqual([]);
    vi.useRealTimers();
  });
});
