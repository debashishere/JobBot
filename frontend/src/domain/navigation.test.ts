import { describe, expect, it } from "vitest";
import type { ApplicationSummary } from "../api/types";
import {
  getVisibleApplicationIds,
  isEditableKeyboardTarget,
  stepSelectedApplicationId,
} from "./navigation";

function makeSummary(
  id: string,
  status: ApplicationSummary["status"],
): ApplicationSummary {
  return {
    application_id: id,
    status,
    claimed_by: null,
    approval_decision: null,
    error: null,
    listing: {
      job_id: `job-${id}`,
      title: `Role ${id}`,
      company: "Acme Corp",
      apply_url: `https://boards.greenhouse.io/acme/jobs/${id}`,
      posted_at: "2026-12-15T10:00:00Z",
      source: "greenhouse",
      location: "Remote",
      work_mode: "remote",
      salary_min: null,
      salary_max: null,
      currency: null,
      canonical_key: `url:boards.greenhouse.io/acme/jobs/${id}`,
    },
    fit_score: 0.9,
    embedding_similarity: 0.85,
    provenance_passed: true,
    used_fallback: false,
    ats_adapter: null,
  };
}

describe("keyboard navigation domain helpers", () => {
  it("computes visible application IDs in flat order for single buckets and priority-bucket order for all", () => {
    const items: ApplicationSummary[] = [
      makeSummary("a-sub", "submitted"),
      makeSummary("a-fail", "failed"),
      makeSummary("a-review", "awaiting_approval"),
      makeSummary("a-ready", "pending_submission"),
    ];

    expect(getVisibleApplicationIds(items, "failed")).toEqual([
      "a-sub",
      "a-fail",
      "a-review",
      "a-ready",
    ]);

    expect(getVisibleApplicationIds(items, "all")).toEqual([
      "a-review",
      "a-ready",
      "a-fail",
      "a-sub",
    ]);

    expect(
      getVisibleApplicationIds(items, "all", new Set(["ready_to_submit"])),
    ).toEqual(["a-review", "a-fail", "a-sub"]);
  });

  it("steps selected application ID forward (next) and backward (prev) cleanly", () => {
    const ids = ["app-1", "app-2", "app-3"];

    expect(stepSelectedApplicationId([], null, "next")).toBeNull();
    expect(stepSelectedApplicationId(ids, null, "next")).toBe("app-1");
    expect(stepSelectedApplicationId(ids, null, "prev")).toBe("app-3");
    expect(stepSelectedApplicationId(ids, "missing", "next")).toBe("app-1");
    expect(stepSelectedApplicationId(ids, "app-1", "next")).toBe("app-2");
    expect(stepSelectedApplicationId(ids, "app-3", "next")).toBe("app-3");
    expect(stepSelectedApplicationId(ids, "app-2", "prev")).toBe("app-1");
    expect(stepSelectedApplicationId(ids, "app-1", "prev")).toBe("app-1");
  });

  it("identifies editable DOM targets where keyboard shortcuts must be ignored", () => {
    const input = document.createElement("input");
    const textarea = document.createElement("textarea");
    const select = document.createElement("select");
    const editableDiv = document.createElement("div");
    editableDiv.setAttribute("contenteditable", "true");
    const button = document.createElement("button");

    expect(isEditableKeyboardTarget(input)).toBe(true);
    expect(isEditableKeyboardTarget(textarea)).toBe(true);
    expect(isEditableKeyboardTarget(select)).toBe(true);
    expect(isEditableKeyboardTarget(editableDiv)).toBe(true);
    expect(isEditableKeyboardTarget(button)).toBe(false);
    expect(isEditableKeyboardTarget(null)).toBe(false);
  });
});
