import { useEffect, useState } from "react";
import type {
  ApplicationDetail,
  ApprovalDecision,
  RetryApplicationPayload,
} from "../api/types";
import { isRetryEligible } from "../domain/retry";
import { ArtifactsViewer, type ArtifactTextFetcher } from "./ArtifactsViewer";
import { RetryRecoveryForm } from "./RetryRecoveryForm";
import { StatusBadge } from "./StatusBadge";

type DetailTab = "overview" | "artifacts" | "history";

function formatPercent(value: number | null): string {
  if (value === null) {
    return "—";
  }
  return `${Math.round(value * 100)}%`;
}

function formatList(items: readonly string[]): string {
  return items.length > 0 ? items.join(", ") : "None";
}

function formatSalary(detail: ApplicationDetail["listing"]): string | null {
  const { salary_min, salary_max, currency } = detail;
  if (salary_min === null && salary_max === null) {
    return null;
  }
  const prefix = currency ? `${currency} ` : "";
  if (salary_min !== null && salary_max !== null) {
    return `${prefix}${salary_min.toLocaleString()} – ${salary_max.toLocaleString()}`;
  }
  const single = salary_min ?? salary_max;
  return `${prefix}${single?.toLocaleString() ?? ""}`;
}

interface DetailMetricRowProps {
  label: string;
  value: string;
}

function DetailMetricRow({ label, value }: DetailMetricRowProps) {
  return (
    <div className="detail-kv-list__row">
      <dt className="detail-kv-list__term">{label}</dt>
      <dd className="detail-kv-list__value">{value}</dd>
    </div>
  );
}

interface ApplicationDetailPaneProps {
  applicationId: string;
  detail: ApplicationDetail | null;
  loading: boolean;
  errorMessage: string | null;
  onClose: () => void;
  onApproval?: (applicationId: string, decision: ApprovalDecision) => void;
  approving?: boolean;
  onRetry?: (
    applicationId: string,
    payload: RetryApplicationPayload,
  ) => Promise<void> | void;
  retrying?: boolean;
  retryError?: string | null;
  retryFocusSeq?: number;
  fetchArtifactText: ArtifactTextFetcher;
}

export function ApplicationDetailPane({
  applicationId,
  detail,
  loading,
  errorMessage,
  onClose,
  onApproval,
  approving = false,
  onRetry,
  retrying = false,
  retryError = null,
  retryFocusSeq = 0,
  fetchArtifactText,
}: ApplicationDetailPaneProps) {
  const [activeTab, setActiveTab] = useState<DetailTab>("overview");

  useEffect(() => {
    setActiveTab("overview");
  }, [applicationId, retryFocusSeq]);

  const salaryLabel = detail ? formatSalary(detail.listing) : null;

  return (
    <aside className="detail-pane" aria-label="Application detail">
      {loading && !detail ? (
        <div className="detail-pane__state" role="status">
          <div className="detail-pane__state-header">
            <span>Loading {applicationId}...</span>
            <button
              type="button"
              className="detail-pane__close"
              aria-label="Close detail pane"
              onClick={onClose}
            >
              Close
            </button>
          </div>
        </div>
      ) : errorMessage && !detail ? (
        <div className="detail-pane__state detail-pane__state--error">
          <div className="detail-pane__state-header">
            <span role="alert">{errorMessage}</span>
            <button
              type="button"
              className="detail-pane__close"
              aria-label="Close detail pane"
              onClick={onClose}
            >
              Close
            </button>
          </div>
        </div>
      ) : detail ? (
        <>
          <header className="detail-pane__header">
            <div className="detail-pane__header-top">
              <div className="detail-pane__title-block">
                <h2 className="detail-pane__title">{detail.listing.title}</h2>
                <p className="detail-pane__company">{detail.listing.company}</p>
              </div>
              <button
                type="button"
                className="detail-pane__close"
                aria-label="Close detail pane"
                onClick={onClose}
              >
                Close
              </button>
            </div>

            <div className="detail-pane__meta-row">
              <StatusBadge status={detail.status} />
              <a
                className="detail-pane__external-link"
                href={detail.listing.apply_url}
                target="_blank"
                rel="noopener noreferrer"
              >
                Open posting ↗
              </a>
              {detail.status === "awaiting_approval" && onApproval && (
                <div className="detail-pane__actions">
                  <button
                    type="button"
                    className="triage-button triage-button--approve"
                    disabled={approving}
                    onClick={() => onApproval(detail.application_id, "approve")}
                  >
                    Approve
                  </button>
                  <button
                    type="button"
                    className="triage-button triage-button--skip"
                    disabled={approving}
                    onClick={() => onApproval(detail.application_id, "skip")}
                  >
                    Skip
                  </button>
                </div>
              )}
            </div>

            {detail.status === "failed" && (
              <div
                className="detail-pane__error-banner"
                role="status"
                aria-label="Failure details"
              >
                {detail.error || "Application failed."}
              </div>
            )}

            {errorMessage && (
              <div className="detail-pane__error-banner" role="alert">
                {errorMessage}
              </div>
            )}

            <div className="detail-tabs" role="tablist" aria-label="Detail sections">
              <button
                type="button"
                role="tab"
                id="detail-tab-overview"
                aria-selected={activeTab === "overview"}
                aria-controls="detail-tabpanel-overview"
                className="detail-tab"
                onClick={() => setActiveTab("overview")}
              >
                Overview
              </button>
              <button
                type="button"
                role="tab"
                id="detail-tab-artifacts"
                aria-selected={activeTab === "artifacts"}
                aria-controls="detail-tabpanel-artifacts"
                className="detail-tab"
                onClick={() => setActiveTab("artifacts")}
              >
                Artifacts
              </button>
              <button
                type="button"
                role="tab"
                id="detail-tab-history"
                aria-selected={activeTab === "history"}
                aria-controls="detail-tabpanel-history"
                className="detail-tab"
                onClick={() => setActiveTab("history")}
              >
                History
              </button>
            </div>
          </header>

          <div className="detail-pane__body">
            {activeTab === "overview" ? (
                <div
                id="detail-tabpanel-overview"
                role="tabpanel"
                aria-labelledby="detail-tab-overview"
                className="detail-sections"
              >
                {isRetryEligible(detail.status) && (
                  <RetryRecoveryForm
                    applicationId={detail.application_id}
                    status={detail.status}
                    focusSeq={retryFocusSeq}
                    onRetry={onRetry}
                    retrying={retrying}
                    errorMessage={retryError}
                  />
                )}
                <section className="detail-section" aria-label="Match Assessment">
                  <h3 className="detail-section__heading">Match Assessment</h3>
                  {detail.match_assessment ? (
                    <dl className="detail-kv-list">
                      <DetailMetricRow
                        label="Fit score"
                        value={formatPercent(detail.match_assessment.fit_score)}
                      />
                      <DetailMetricRow
                        label="Embedding similarity"
                        value={formatPercent(
                          detail.match_assessment.embedding_similarity,
                        )}
                      />
                      <DetailMetricRow
                        label="Matching highlights"
                        value={formatList(
                          detail.match_assessment.matching_highlights,
                        )}
                      />
                      <DetailMetricRow
                        label="Missing must-haves"
                        value={formatList(
                          detail.match_assessment.missing_must_haves,
                        )}
                      />
                      <DetailMetricRow
                        label="Hard constraint rejections"
                        value={formatList(
                          detail.match_assessment.hard_constraint_rejections,
                        )}
                      />
                      <DetailMetricRow
                        label="Top bullet IDs"
                        value={formatList(detail.match_assessment.top_bullet_ids)}
                      />
                      {detail.match_assessment.skipped_reason && (
                        <DetailMetricRow
                          label="Skipped reason"
                          value={detail.match_assessment.skipped_reason}
                        />
                      )}
                    </dl>
                  ) : (
                    <p className="detail-section__empty">
                      No match assessment recorded yet.
                    </p>
                  )}
                </section>

                <section className="detail-section" aria-label="Provenance">
                  <h3 className="detail-section__heading">Provenance</h3>
                  {detail.tailored_package ? (
                    <dl className="detail-kv-list">
                      <DetailMetricRow
                        label="Verification"
                        value={
                          detail.tailored_package.provenance_report.passed
                            ? "Passed"
                            : "Failed"
                        }
                      />
                      <DetailMetricRow
                        label="Used fallback"
                        value={
                          detail.tailored_package.provenance_report.used_fallback
                            ? "Yes"
                            : "No"
                        }
                      />
                      <DetailMetricRow
                        label="Retries"
                        value={String(
                          detail.tailored_package.provenance_report.retries,
                        )}
                      />
                      <DetailMetricRow
                        label="Kept bullets"
                        value={formatList(detail.tailored_package.kept_bullet_ids)}
                      />
                      <DetailMetricRow
                        label="Trimmed bullets"
                        value={formatList(
                          detail.tailored_package.trimmed_bullet_ids,
                        )}
                      />
                      <DetailMetricRow
                        label="Fallback bullets"
                        value={formatList(
                          detail.tailored_package.provenance_report
                            .fallback_bullet_ids,
                        )}
                      />
                      <DetailMetricRow
                        label="Violations"
                        value={formatList(
                          detail.tailored_package.provenance_report.violations,
                        )}
                      />
                      {detail.tailored_package.auto_approved && (
                        <DetailMetricRow
                          label="Auto-approved"
                          value={
                            detail.tailored_package.auto_approved_reason || "Yes"
                          }
                        />
                      )}
                    </dl>
                  ) : (
                    <p className="detail-section__empty">
                      No tailored package generated yet.
                    </p>
                  )}
                </section>

                <section className="detail-section" aria-label="Submission Outcome">
                  <h3 className="detail-section__heading">Submission Outcome</h3>
                  {detail.submission_outcome ? (
                    <dl className="detail-kv-list">
                      <DetailMetricRow
                        label="ATS adapter"
                        value={detail.submission_outcome.ats_adapter}
                      />
                      <DetailMetricRow
                        label="Mode"
                        value={detail.submission_outcome.mode}
                      />
                      <DetailMetricRow
                        label="Submitted at"
                        value={detail.submission_outcome.submitted_at || "—"}
                      />
                      <DetailMetricRow
                        label="Final URL"
                        value={detail.submission_outcome.final_url || "—"}
                      />
                      <DetailMetricRow
                        label="Confirmation"
                        value={detail.submission_outcome.confirmation_text || "—"}
                      />
                    </dl>
                  ) : (
                    <p className="detail-section__empty">
                      No submission attempt recorded yet.
                    </p>
                  )}
                </section>

                <section className="detail-section" aria-label="Job Description">
                  <h3 className="detail-section__heading">Job Description</h3>
                  <dl className="detail-kv-list">
                    <DetailMetricRow label="Source" value={detail.listing.source} />
                    <DetailMetricRow
                      label="Location"
                      value={detail.listing.location || "—"}
                    />
                    <DetailMetricRow
                      label="Work mode"
                      value={detail.listing.work_mode || "—"}
                    />
                    {salaryLabel && (
                      <DetailMetricRow label="Salary" value={salaryLabel} />
                    )}
                    <DetailMetricRow
                      label="Posted"
                      value={detail.listing.posted_at}
                    />
                  </dl>
                  <div className="detail-description">
                    {detail.listing.description || "No description provided."}
                  </div>
                </section>
              </div>
            ) : activeTab === "artifacts" ? (
              <div
                id="detail-tabpanel-artifacts"
                role="tabpanel"
                aria-labelledby="detail-tab-artifacts"
              >
                <ArtifactsViewer
                  detail={detail}
                  fetchArtifactText={fetchArtifactText}
                />
              </div>
            ) : (
              <div
                id="detail-tabpanel-history"
                role="tabpanel"
                aria-labelledby="detail-tab-history"
              >
                <section className="detail-section" aria-label="Audit History">
                  <h3 className="detail-section__heading">Audit History</h3>
                  {detail.audit_history.length === 0 ? (
                    <p className="detail-section__empty">
                      No audit transitions recorded yet.
                    </p>
                  ) : (
                    <ol className="audit-history-list" aria-label="Audit history">
                      {detail.audit_history.map((entry, index) => (
                        <li
                          key={`${entry.created_at ?? "ts"}-${entry.status}-${index}`}
                          className="audit-history-item"
                        >
                          <div className="audit-history-item__top">
                            <StatusBadge status={entry.status} />
                            {entry.stage && (
                              <span className="audit-history-item__stage">
                                {entry.stage}
                              </span>
                            )}
                            <span className="audit-history-item__time">
                              {entry.created_at || "—"}
                            </span>
                          </div>
                          {entry.detail && (
                            <p className="audit-history-item__detail">
                              {entry.detail}
                            </p>
                          )}
                        </li>
                      ))}
                    </ol>
                  )}
                </section>
              </div>
            )}
          </div>
        </>
      ) : null}
    </aside>
  );
}
