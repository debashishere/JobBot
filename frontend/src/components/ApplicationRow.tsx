import type { ApplicationStatus, ApplicationSummary } from "../api/types";

const STATUS_META: Record<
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

function formatFitScore(fitScore: number | null): string {
  if (fitScore === null) {
    return "—";
  }
  return `${Math.round(fitScore * 100)}%`;
}

interface ApplicationRowProps {
  application: ApplicationSummary;
}

export function ApplicationRow({ application }: ApplicationRowProps) {
  const statusMeta = STATUS_META[application.status];
  const sourceWorkMode = application.listing.work_mode
    ? `${application.listing.source} / ${application.listing.work_mode}`
    : application.listing.source;

  return (
    <li className="application-row" data-application-id={application.application_id}>
      <div className="application-row__primary">
        <p className="application-row__title">{application.listing.title}</p>
        <p className="application-row__company">{application.listing.company}</p>
      </div>
      <span className="application-row__source">{sourceWorkMode}</span>
      <span className="application-row__score" aria-label="Fit score">
        {formatFitScore(application.fit_score)}
      </span>
      <span className={`status-badge ${statusMeta.toneClass}`}>
        {statusMeta.label}
      </span>
    </li>
  );
}
