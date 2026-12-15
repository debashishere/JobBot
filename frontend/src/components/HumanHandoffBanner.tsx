import type { HandoffDecision, PendingHandoff } from "../api/types";

export interface HumanHandoffBannerProps {
  handoff: PendingHandoff;
  resolving: boolean;
  errorMessage: string | null;
  onResolve: (decision: HandoffDecision) => void;
}

export function HumanHandoffBanner({
  handoff,
  resolving,
  errorMessage,
  onResolve,
}: HumanHandoffBannerProps) {
  return (
    <section
      className="handoff-banner"
      role="region"
      aria-label="Human handoff required"
    >
      <div className="handoff-banner__header">
        <div>
          <span className="handoff-banner__eyebrow">Human Handoff Required</span>
          <h2 className="handoff-banner__title">
            {handoff.title} — {handoff.company}
          </h2>
        </div>
        <span className="handoff-banner__mode">
          {handoff.mode === "live" ? "Live mode" : "Stop before submit"}
        </span>
      </div>

      <dl className="handoff-banner__meta">
        <div className="handoff-banner__meta-item">
          <dt>Reason</dt>
          <dd>{handoff.reason}</dd>
        </div>
        {handoff.current_url && (
          <div className="handoff-banner__meta-item">
            <dt>Current URL</dt>
            <dd>
              <a
                href={handoff.current_url}
                target="_blank"
                rel="noreferrer"
                className="handoff-banner__link"
              >
                {handoff.current_url}
              </a>
            </dd>
          </div>
        )}
      </dl>

      {handoff.missing_fields.length > 0 && (
        <div className="handoff-banner__missing">
          <span className="handoff-banner__missing-label">
            Missing required fields:
          </span>
          <ul className="handoff-banner__missing-list">
            {handoff.missing_fields.map((field) => (
              <li key={field}>{field}</li>
            ))}
          </ul>
        </div>
      )}

      {errorMessage && (
        <div className="handoff-banner__error" role="alert">
          {errorMessage}
        </div>
      )}

      <div className="handoff-banner__actions">
        <button
          type="button"
          className="btn-run btn-run--primary"
          disabled={resolving}
          onClick={() => onResolve("submitted")}
        >
          Mark Submitted
        </button>
        <button
          type="button"
          className="btn-run"
          disabled={resolving}
          onClick={() => onResolve("skip")}
        >
          Skip
        </button>
        <button
          type="button"
          className="btn-run btn-run--danger"
          disabled={resolving}
          onClick={() => onResolve("fail")}
        >
          Fail
        </button>
      </div>
    </section>
  );
}
