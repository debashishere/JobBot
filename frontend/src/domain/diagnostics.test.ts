import { describe, expect, it } from "vitest";
import {
  DOCTOR_STATUS_META,
  formatConfigRuleList,
  formatLatencyMs,
} from "./diagnostics";

describe("DOCTOR_STATUS_META", () => {
  it("maps pass, warn, and fail statuses to labels and tone classes", () => {
    expect(DOCTOR_STATUS_META.pass).toEqual({
      label: "Pass",
      toneClass: "doctor-badge--pass",
    });
    expect(DOCTOR_STATUS_META.warn).toEqual({
      label: "Warn",
      toneClass: "doctor-badge--warn",
    });
    expect(DOCTOR_STATUS_META.fail).toEqual({
      label: "Fail",
      toneClass: "doctor-badge--fail",
    });
  });
});

describe("formatLatencyMs", () => {
  it("returns null when latency is absent", () => {
    expect(formatLatencyMs(null)).toBeNull();
  });

  it("formats sub-millisecond and fractional millisecond latencies", () => {
    expect(formatLatencyMs(0.4)).toBe("< 1 ms");
    expect(formatLatencyMs(12.34)).toBe("12.3 ms");
    expect(formatLatencyMs(436.9)).toBe("436.9 ms");
  });
});

describe("formatConfigRuleList", () => {
  it("joins configured entries and provides a clean fallback when empty", () => {
    expect(formatConfigRuleList([])).toBe("None");
    expect(formatConfigRuleList([], "Any")).toBe("Any");
    expect(formatConfigRuleList(["greenhouse", "lever"])).toBe(
      "greenhouse, lever",
    );
  });
});
