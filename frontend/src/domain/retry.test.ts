import { describe, expect, it } from "vitest";
import { APPLICATION_STATUSES } from "../api/types";
import {
  buildRetryPayload,
  canSubmitRetry,
  getDefaultRetryTarget,
  isRetryEligible,
  REQUEUE_TARGET_OPTIONS,
  requiresSubmissionRequeueConfirmation,
} from "./retry";

describe("retry recovery domain helpers", () => {
  it("exposes retry eligibility only for failed and submission statuses", () => {
    const eligible = APPLICATION_STATUSES.filter((status) =>
      isRetryEligible(status),
    );
    expect(eligible).toEqual(["submission", "failed"]);
  });

  it("requires explicit ADR-0005 confirmation only for submission status", () => {
    expect(requiresSubmissionRequeueConfirmation("submission")).toBe(true);
    expect(requiresSubmissionRequeueConfirmation("failed")).toBe(false);
    expect(requiresSubmissionRequeueConfirmation("pending_submission")).toBe(
      false,
    );
  });

  it("exposes the 3 valid target stages and defaults deterministically", () => {
    expect(REQUEUE_TARGET_OPTIONS.map((option) => option.value)).toEqual([
      "pending_matching",
      "pending_tailoring",
      "pending_submission",
    ]);
    expect(getDefaultRetryTarget("failed")).toBe("pending_matching");
    expect(getDefaultRetryTarget("submission")).toBe("pending_submission");
  });

  it("gates submission until confirmed for submission status and non-submitting", () => {
    expect(canSubmitRetry("failed", false, false)).toBe(true);
    expect(canSubmitRetry("failed", false, true)).toBe(false);
    expect(canSubmitRetry("submission", false, false)).toBe(false);
    expect(canSubmitRetry("submission", true, false)).toBe(true);
    expect(canSubmitRetry("submission", true, true)).toBe(false);
    expect(canSubmitRetry("awaiting_approval", true, false)).toBe(false);
  });

  it("builds retry request payload with trimmed optional detail and ADR-0005 flag", () => {
    expect(
      buildRetryPayload("failed", "pending_tailoring", "   ", false),
    ).toEqual({
      target_status: "pending_tailoring",
    });

    expect(
      buildRetryPayload(
        "failed",
        "pending_matching",
        "  Retry after LLM timeout  ",
        false,
      ),
    ).toEqual({
      target_status: "pending_matching",
      detail: "Retry after LLM timeout",
    });

    expect(
      buildRetryPayload(
        "submission",
        "pending_submission",
        "Verified not submitted on ATS",
        true,
      ),
    ).toEqual({
      target_status: "pending_submission",
      detail: "Verified not submitted on ATS",
      confirm_submission_requeue: true,
    });
  });
});
