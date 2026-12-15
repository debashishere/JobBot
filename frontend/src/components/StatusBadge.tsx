import type { ApplicationStatus } from "../api/types";

export const STATUS_META: Record<
  ApplicationStatus,
  { label: string; toneClass: string }
> = {
  awaiting_approval: {
    label: "Awaiting Approval",
    toneClass: "status-badge--review",
  },
  pending_submission: {
    label: "Pending Submission",
    toneClass: "status-badge--ready",
  },
  pending_matching: {
    label: "Pending Matching",
    toneClass: "status-badge--progress",
  },
  matching: {
    label: "Matching",
    toneClass: "status-badge--progress",
  },
  pending_tailoring: {
    label: "Pending Tailoring",
    toneClass: "status-badge--progress",
  },
  tailoring: {
    label: "Tailoring",
    toneClass: "status-badge--progress",
  },
  submission: {
    label: "Submission",
    toneClass: "status-badge--progress",
  },
  failed: {
    label: "Failed",
    toneClass: "status-badge--failed",
  },
  submitted: {
    label: "Submitted",
    toneClass: "status-badge--submitted",
  },
  skipped: {
    label: "Skipped",
    toneClass: "status-badge--skipped",
  },
};

interface StatusBadgeProps {
  status: ApplicationStatus;
}

export function StatusBadge({ status }: StatusBadgeProps) {
  const meta = STATUS_META[status];
  return <span className={`status-badge ${meta.toneClass}`}>{meta.label}</span>;
}
