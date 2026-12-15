import type { ApplicationSummary, ApprovalDecision } from "../api/types";
import { StatusBadge } from "./StatusBadge";

function formatFitScore(fitScore: number | null): string {
  if (fitScore === null) {
    return "—";
  }
  return `${Math.round(fitScore * 100)}%`;
}

interface ApplicationRowProps {
  application: ApplicationSummary;
  selected?: boolean;
  onSelect?: (applicationId: string) => void;
  onApproval?: (applicationId: string, decision: ApprovalDecision) => void;
  approving?: boolean;
  onRetrySelect?: (applicationId: string) => void;
}

export function ApplicationRow({
  application,
  selected = false,
  onSelect,
  onApproval,
  approving = false,
  onRetrySelect,
}: ApplicationRowProps) {
  const sourceWorkMode = application.listing.work_mode
    ? `${application.listing.source} / ${application.listing.work_mode}`
    : application.listing.source;

  const rowClassName = selected
    ? "application-row application-row--selected"
    : "application-row";

  const showInlineApproval =
    application.status === "awaiting_approval" && Boolean(onApproval);
  const showInlineRetry =
    application.status === "failed" && Boolean(onRetrySelect);

  function handleSelect() {
    onSelect?.(application.application_id);
  }

  return (
    <li
      className={rowClassName}
      data-application-id={application.application_id}
      data-selected={selected ? "true" : "false"}
      onClick={(event) => {
        const target = event.target;
        if (target instanceof Element && target.closest("button, a")) {
          return;
        }
        handleSelect();
      }}
    >
      <div className="application-row__primary">
        <button
          type="button"
          className="application-row__select"
          aria-pressed={selected}
          onClick={handleSelect}
        >
          <span className="application-row__title">{application.listing.title}</span>
          <span className="application-row__company">
            {application.listing.company}
          </span>
        </button>
      </div>
      <span className="application-row__source">{sourceWorkMode}</span>
      <span className="application-row__score" aria-label="Fit score">
        {formatFitScore(application.fit_score)}
      </span>
      <div className="application-row__status-cell">
        <StatusBadge status={application.status} />
        {showInlineApproval && (
          <div className="application-row__actions">
            <button
              type="button"
              className="triage-button triage-button--approve"
              disabled={approving}
              onClick={(event) => {
                event.stopPropagation();
                onApproval?.(application.application_id, "approve");
              }}
            >
              Approve
            </button>
            <button
              type="button"
              className="triage-button triage-button--skip"
              disabled={approving}
              onClick={(event) => {
                event.stopPropagation();
                onApproval?.(application.application_id, "skip");
              }}
            >
              Skip
            </button>
          </div>
        )}
        {showInlineRetry && (
          <div className="application-row__actions">
            <button
              type="button"
              className="triage-button triage-button--retry"
              onClick={(event) => {
                event.stopPropagation();
                onRetrySelect?.(application.application_id);
              }}
            >
              Retry
            </button>
          </div>
        )}
      </div>
    </li>
  );
}
