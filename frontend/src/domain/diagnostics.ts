import type { DoctorCheckStatus } from "../api/types";

export const DOCTOR_STATUS_META: Record<
  DoctorCheckStatus,
  { label: string; toneClass: string }
> = {
  pass: { label: "Pass", toneClass: "doctor-badge--pass" },
  warn: { label: "Warn", toneClass: "doctor-badge--warn" },
  fail: { label: "Fail", toneClass: "doctor-badge--fail" },
};

export function formatLatencyMs(latencyMs: number | null): string | null {
  if (latencyMs === null) {
    return null;
  }
  if (latencyMs < 1) {
    return "< 1 ms";
  }
  return `${latencyMs.toFixed(1)} ms`;
}

export function formatConfigRuleList(
  values: readonly string[],
  emptyFallback = "None",
): string {
  if (values.length === 0) {
    return emptyFallback;
  }
  return values.join(", ");
}
