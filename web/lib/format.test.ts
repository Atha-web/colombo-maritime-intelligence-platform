import { describe, expect, it } from "vitest";
import { fmtAge, fmtLatLon, fmtNum, fmtRange, fmtRelative, fmtTime } from "./format";

describe("fmtTime", () => {
  it("renders Sri Lanka Standard Time (UTC+5:30)", () => {
    expect(fmtTime("2026-11-19T00:00:00Z")).toBe("19 Nov 05:30 SLST");
  });
  it("handles missing and invalid input", () => {
    expect(fmtTime(null)).toBe("—");
    expect(fmtTime("nope")).toBe("—");
  });
});

describe("fmtRange", () => {
  it("omits the date when both ends fall on the centre's day", () => {
    expect(fmtRange("2026-11-19T01:00:00Z", "2026-11-19T05:00:00Z", "2026-11-19T03:00:00Z")).toBe("06:30–10:30");
  });
  it("adds the date when an end is on another day", () => {
    expect(fmtRange("2026-11-19T01:00:00Z", "2026-11-20T05:00:00Z", "2026-11-19T03:00:00Z")).toContain("20 Nov");
  });
  it("is empty without bounds", () => expect(fmtRange(null, null)).toBe(""));
});

describe("fmtRelative", () => {
  const now = Date.parse("2026-11-19T12:00:00Z");
  it("describes the future and the past", () => {
    expect(fmtRelative("2026-11-19T14:30:00Z", now)).toBe("in 2 h 30 min");
    expect(fmtRelative("2026-11-19T11:15:00Z", now)).toBe("45 min ago");
    expect(fmtRelative("2026-11-23T12:00:00Z", now)).toBe("in 4 days");
    expect(fmtRelative("2026-11-19T12:00:10Z", now)).toBe("now");
  });
});

describe("misc formatters", () => {
  it("formats ages", () => {
    expect(fmtAge(0.2)).toBe("just now");
    expect(fmtAge(5)).toBe("5 min ago");
    expect(fmtAge(125)).toBe("2 h 5 min ago");
  });
  it("formats numbers and coordinates", () => {
    expect(fmtNum(12.345, 1, " kn")).toBe("12.3 kn");
    expect(fmtNum(null)).toBe("—");
    expect(fmtLatLon(6.9514, -79.8478)).toBe("6.9514° N, 79.8478° W");
  });
});
