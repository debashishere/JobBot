import type {
  ApplicationStatus,
  ApplicationSummary,
  QueueStatusCounts,
} from "../api/types";

export type QueueBucketKey =
  | "needs_review"
  | "ready_to_submit"
  | "in_progress"
  | "failed"
  | "submitted"
  | "skipped";

export type QueueBucketId = "all" | QueueBucketKey;

export interface QueueBucketDefinition {
  readonly id: QueueBucketKey;
  readonly label: string;
  readonly statuses: readonly ApplicationStatus[];
}

export const QUEUE_BUCKETS: readonly QueueBucketDefinition[] = [
  {
    id: "needs_review",
    label: "Needs Review",
    statuses: ["awaiting_approval"],
  },
  {
    id: "ready_to_submit",
    label: "Ready to Submit",
    statuses: ["pending_submission"],
  },
  {
    id: "in_progress",
    label: "In Progress",
    statuses: [
      "pending_matching",
      "matching",
      "pending_tailoring",
      "tailoring",
      "submission",
    ],
  },
  {
    id: "failed",
    label: "Failed",
    statuses: ["failed"],
  },
  {
    id: "submitted",
    label: "Submitted",
    statuses: ["submitted"],
  },
  {
    id: "skipped",
    label: "Skipped",
    statuses: ["skipped"],
  },
] as const;

const VALID_BUCKET_IDS = new Set<QueueBucketId>([
  "all",
  ...QUEUE_BUCKETS.map((bucket) => bucket.id),
]);

const STATUS_TO_BUCKET = new Map<ApplicationStatus, QueueBucketKey>(
  QUEUE_BUCKETS.flatMap((bucket) =>
    bucket.statuses.map((status) => [status, bucket.id] as const),
  ),
);

export type BucketCounts = Record<QueueBucketId, number>;

export function isQueueBucketId(value: string): value is QueueBucketId {
  return VALID_BUCKET_IDS.has(value as QueueBucketId);
}

export function bucketStatuses(bucket: QueueBucketId): readonly ApplicationStatus[] {
  if (bucket === "all") {
    return [];
  }
  const found = QUEUE_BUCKETS.find((entry) => entry.id === bucket);
  return found ? found.statuses : [];
}

export function computeBucketCounts(counts: QueueStatusCounts): BucketCounts {
  const result: BucketCounts = {
    all: 0,
    needs_review: 0,
    ready_to_submit: 0,
    in_progress: 0,
    failed: 0,
    submitted: 0,
    skipped: 0,
  };
  for (const bucket of QUEUE_BUCKETS) {
    let sum = 0;
    for (const status of bucket.statuses) {
      sum += counts[status] ?? 0;
    }
    result[bucket.id] = sum;
    result.all += sum;
  }
  return result;
}

export function resolveDefaultBucket(counts: QueueStatusCounts): QueueBucketId {
  return counts.awaiting_approval > 0 ? "needs_review" : "all";
}

export interface ApplicationBucketGroup {
  readonly bucket: QueueBucketDefinition;
  readonly items: readonly ApplicationSummary[];
}

export function groupApplicationsByBucket(
  items: readonly ApplicationSummary[],
): ApplicationBucketGroup[] {
  const grouped = new Map<QueueBucketKey, ApplicationSummary[]>();
  for (const bucket of QUEUE_BUCKETS) {
    grouped.set(bucket.id, []);
  }
  for (const item of items) {
    const key = STATUS_TO_BUCKET.get(item.status);
    if (key) {
      grouped.get(key)?.push(item);
    }
  }
  return QUEUE_BUCKETS.flatMap((bucket) => {
    const bucketItems = grouped.get(bucket.id) ?? [];
    return bucketItems.length > 0 ? [{ bucket, items: bucketItems }] : [];
  });
}

export interface ParsedQueueQueryState {
  bucket: QueueBucketId | null;
  q: string;
  source: string;
}

export interface QueueQueryState {
  bucket: QueueBucketId;
  q: string;
  source: string;
  app?: string | null;
}

export function parseQueueQueryParams(search: string): ParsedQueueQueryState {
  const params = new URLSearchParams(search);
  const rawBucket = params.get("bucket")?.trim() ?? "";
  const bucket = rawBucket && isQueueBucketId(rawBucket) ? rawBucket : null;
  const q = (params.get("q") ?? "").trim();
  const source = (params.get("source") ?? "").trim();
  return { bucket, q, source };
}

export function parseSelectedAppParam(search: string): string | null {
  const params = new URLSearchParams(search);
  const app = (params.get("app") ?? "").trim();
  return app || null;
}

export function serializeQueueQueryParams(state: QueueQueryState): string {
  const params = new URLSearchParams();
  params.set("bucket", state.bucket);
  const q = state.q.trim();
  if (q) {
    params.set("q", q);
  }
  const source = state.source.trim();
  if (source) {
    params.set("source", source);
  }
  const app = (state.app ?? "").trim();
  if (app) {
    params.set("app", app);
  }
  const encoded = params.toString();
  return encoded ? `?${encoded}` : "";
}
