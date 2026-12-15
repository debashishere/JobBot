import { useEffect, useId, useRef, useState } from "react";
import type {
  RequeueSourceStatus,
  RequeueTargetStatus,
  RetryApplicationPayload,
} from "../api/types";
import {
  buildRetryPayload,
  canSubmitRetry,
  getDefaultRetryTarget,
  REQUEUE_TARGET_OPTIONS,
  requiresSubmissionRequeueConfirmation,
} from "../domain/retry";

interface RetryRecoveryFormProps {
  applicationId: string;
  status: RequeueSourceStatus;
  focusSeq?: number;
  onRetry?: (
    applicationId: string,
    payload: RetryApplicationPayload,
  ) => Promise<void> | void;
  retrying?: boolean;
  errorMessage?: string | null;
}

export function RetryRecoveryForm({
  applicationId,
  status,
  focusSeq = 0,
  onRetry,
  retrying = false,
  errorMessage = null,
}: RetryRecoveryFormProps) {
  const selectId = useId();
  const detailInputId = useId();
  const confirmCheckboxId = useId();
  const targetSelectRef = useRef<HTMLSelectElement>(null);

  const [targetStatus, setTargetStatus] = useState<RequeueTargetStatus>(() =>
    getDefaultRetryTarget(status),
  );
  const [detailNote, setDetailNote] = useState<string>("");
  const [confirmed, setConfirmed] = useState<boolean>(false);

  const needsConfirmation = requiresSubmissionRequeueConfirmation(status);
  const submitAllowed = canSubmitRetry(status, confirmed, retrying);

  useEffect(() => {
    setTargetStatus(getDefaultRetryTarget(status));
    setDetailNote("");
    setConfirmed(false);
  }, [applicationId, status]);

  useEffect(() => {
    if (focusSeq > 0) {
      targetSelectRef.current?.focus();
    }
  }, [focusSeq]);

  return (
    <section
      className="detail-section detail-section--recovery"
      aria-label="Manual recovery"
    >
      <h3 className="detail-section__heading">Manual Recovery</h3>
      <form
        className="recovery-form"
        onSubmit={(event) => {
          event.preventDefault();
          if (!submitAllowed) {
            return;
          }
          const payload = buildRetryPayload(
            status,
            targetStatus,
            detailNote,
            confirmed,
          );
          void onRetry?.(applicationId, payload);
        }}
      >
        <div className="recovery-form__field">
          <label className="recovery-form__label" htmlFor={selectId}>
            Target stage
          </label>
          <select
            ref={targetSelectRef}
            id={selectId}
            className="recovery-form__select"
            value={targetStatus}
            onChange={(event) =>
              setTargetStatus(event.target.value as RequeueTargetStatus)
            }
          >
            {REQUEUE_TARGET_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </div>

        <div className="recovery-form__field">
          <label className="recovery-form__label" htmlFor={detailInputId}>
            Detail note (optional)
          </label>
          <input
            id={detailInputId}
            type="text"
            className="recovery-form__input"
            value={detailNote}
            onChange={(event) => setDetailNote(event.target.value)}
            placeholder="Reason for requeuing (optional)"
          />
        </div>

        {needsConfirmation && (
          <div className="recovery-form__confirm">
            <label
              className="recovery-form__checkbox-label"
              htmlFor={confirmCheckboxId}
            >
              <input
                id={confirmCheckboxId}
                type="checkbox"
                className="recovery-form__checkbox"
                checked={confirmed}
                onChange={(event) => setConfirmed(event.target.checked)}
              />
              <span>
                Confirm requeue from active submission (ADR-0005: I checked
                Artifacts/Outcome to avoid double-submission)
              </span>
            </label>
          </div>
        )}

        {errorMessage && (
          <div className="recovery-form__error" role="alert">
            {errorMessage}
          </div>
        )}

        <div className="recovery-form__actions">
          <button
            type="submit"
            className="triage-button triage-button--retry"
            disabled={!submitAllowed}
          >
            Retry
          </button>
        </div>
      </form>
    </section>
  );
}
