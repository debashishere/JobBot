import { describe, expect, it } from "vitest";
import { APPLICATION_STATUSES, type ApplicationSummary, type QueueStatusCounts } from "../api/types";
import {
  QUEUE_BUCKETS,
  bucketStatuses,
  computeBucketCounts,
  groupApplicationsByBucket,
  parseQueueQueryParams,
  parseSelectedAppParam,
  resolveDefaultBucket,
  serializeQueueQueryParams,
} from "./buckets";

function makeCounts(overrides: Partial<QueueStatusCounts> = {}): QueueStatusCounts {
  return {
    pending_matching: 0,
    matching: 0,
    pending_tailoring: 0,
    tailoring: 0,
    awaiting_approval: 0,
    pending_submission: 0,
    submission: 0,
    submitted: 0,
    skipped: 0,
    failed: 0,
    ...overrides,
  };
}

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

describe("Queue Bucket domain logic", () => {
  it("partitions all 10 ApplicationStatus values into 6 priority-ordered Queue Buckets", () => {
    expect(QUEUE_BUCKETS.map((b) => b.label)).toEqual([
      "Needs Review",
      "Ready to Submit",
      "In Progress",
      "Failed",
      "Submitted",
      "Skipped",
    ]);

    const covered = QUEUE_BUCKETS.flatMap((b) => b.statuses);
    expect(new Set(covered).size).toBe(APPLICATION_STATUSES.length);
    for (const status of APPLICATION_STATUSES) {
      expect(covered).toContain(status);
    }

    expect(bucketStatuses("needs_review")).toEqual(["awaiting_approval"]);
    expect(bucketStatuses("ready_to_submit")).toEqual(["pending_submission"]);
    expect(bucketStatuses("in_progress")).toEqual([
      "pending_matching",
      "matching",
      "pending_tailoring",
      "tailoring",
      "submission",
    ]);
    expect(bucketStatuses("failed")).toEqual(["failed"]);
    expect(bucketStatuses("submitted")).toEqual(["submitted"]);
    expect(bucketStatuses("skipped")).toEqual(["skipped"]);
    expect(bucketStatuses("all")).toEqual([]);
  });

  it("computes bucket counts and defaults to Needs Review iff awaiting_approval > 0", () => {
    const countsWithApproval = makeCounts({
      awaiting_approval: 3,
      pending_submission: 2,
      pending_matching: 1,
      tailoring: 4,
      submission: 1,
      failed: 2,
      submitted: 5,
      skipped: 7,
    });

    expect(computeBucketCounts(countsWithApproval)).toEqual({
      all: 25,
      needs_review: 3,
      ready_to_submit: 2,
      in_progress: 6,
      failed: 2,
      submitted: 5,
      skipped: 7,
    });
    expect(resolveDefaultBucket(countsWithApproval)).toBe("needs_review");

    const countsWithoutApproval = makeCounts({
      pending_submission: 1,
      submitted: 2,
    });
    expect(resolveDefaultBucket(countsWithoutApproval)).toBe("all");
  });

  it("groups applications into non-empty Queue Bucket sections in priority order", () => {
    const items: ApplicationSummary[] = [
      makeSummary("a-skipped", "skipped"),
      makeSummary("a-failed", "failed"),
      makeSummary("a-tailoring", "tailoring"),
      makeSummary("a-ready", "pending_submission"),
      makeSummary("a-review", "awaiting_approval"),
      makeSummary("a-matching", "pending_matching"),
    ];

    const groups = groupApplicationsByBucket(items);
    expect(groups.map((g) => g.bucket.id)).toEqual([
      "needs_review",
      "ready_to_submit",
      "in_progress",
      "failed",
      "skipped",
    ]);
    expect(groups.find((g) => g.bucket.id === "in_progress")?.items.map((i) => i.application_id)).toEqual([
      "a-tailoring",
      "a-matching",
    ]);
  });

  it("parses and serializes bucket, q, and source URL query params", () => {
    expect(parseQueueQueryParams("")).toEqual({
      bucket: null,
      q: "",
      source: "",
    });
    expect(parseQueueQueryParams("?bucket=bogus&q=%20staff%20&source=lever")).toEqual({
      bucket: null,
      q: "staff",
      source: "lever",
    });
    expect(parseQueueQueryParams("?bucket=needs_review&q=acme&source=greenhouse")).toEqual({
      bucket: "needs_review",
      q: "acme",
      source: "greenhouse",
    });

    expect(
      serializeQueueQueryParams({
        bucket: "failed",
        q: "platform",
        source: "ashby",
      }),
    ).toBe("?bucket=failed&q=platform&source=ashby");

    expect(
      serializeQueueQueryParams({
        bucket: "all",
        q: "",
        source: "",
      }),
    ).toBe("?bucket=all");
  });

  it("parses and serializes optional ?app=<id> query parameter cleanly", () => {
    expect(parseSelectedAppParam("")).toBeNull();
    expect(parseSelectedAppParam("?bucket=needs_review&app=%20%20")).toBeNull();
    expect(parseSelectedAppParam("?bucket=needs_review&app=app-42")).toBe("app-42");

    expect(
      serializeQueueQueryParams({
        bucket: "needs_review",
        q: "",
        source: "",
        app: "app-42",
      }),
    ).toBe("?bucket=needs_review&app=app-42");

    expect(
      serializeQueueQueryParams({
        bucket: "needs_review",
        q: "acme",
        source: "greenhouse",
        app: "app-42",
      }),
    ).toBe("?bucket=needs_review&q=acme&source=greenhouse&app=app-42");

    expect(
      serializeQueueQueryParams({
        bucket: "needs_review",
        q: "",
        source: "",
        app: "   ",
      }),
    ).toBe("?bucket=needs_review");
  });
});
