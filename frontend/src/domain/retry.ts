import {
  REQUEUE_SOURCE_STATUSES,
  type ApplicationStatus,
  type RequeueSourceStatus,
  type RequeueTargetStatus,
  type RetryApplicationPayload,
} from "../api/types";

export interface RequeueTargetOption {
  readonly value: RequeueTargetStatus;
  readonly label: string;
}

export const REQUEUE_TARGET_OPTIONS: readonly RequeueTargetOption[] = [
  { value: "pending_matching", label: "Pending Matching" },
  { value: "pending_tailoring", label: "Pending Tailoring" },
  { value: "pending_submission", label: "Pending Submission" },
] as const;

const SOURCE_STATUS_SET = new Set<string>(REQUEUE_SOURCE_STATUSES);

export function isRetryEligible(
  status: ApplicationStatus,
): status is RequeueSourceStatus {
  return SOURCE_STATUS_SET.has(status);
}

export function requiresSubmissionRequeueConfirmation(
  status: ApplicationStatus,
): boolean {
  return status === "submission";
}

export function getDefaultRetryTarget(
  status: RequeueSourceStatus,
): RequeueTargetStatus {
  return status === "submission" ? "pending_submission" : "pending_matching";
}

export function canSubmitRetry(
  status: ApplicationStatus,
  confirmed: boolean,
  submitting: boolean,
): boolean {
  if (submitting || !isRetryEligible(status)) {
    return false;
  }
  if (requiresSubmissionRequeueConfirmation(status) && !confirmed) {
    return false;
  }
  return true;
}

export function buildRetryPayload(
  status: ApplicationStatus,
  targetStatus: RequeueTargetStatus,
  detail: string,
  confirmed: boolean,
): RetryApplicationPayload {
  const payload: RetryApplicationPayload = {
    target_status: targetStatus,
  };
  const trimmedDetail = detail.trim();
  if (trimmedDetail) {
    payload.detail = trimmedDetail;
  }
  if (requiresSubmissionRequeueConfirmation(status) && confirmed) {
    payload.confirm_submission_requeue = true;
  }
  return payload;
}
