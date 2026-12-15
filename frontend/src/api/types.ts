export const APPLICATION_STATUSES = [
  "pending_matching",
  "matching",
  "pending_tailoring",
  "tailoring",
  "awaiting_approval",
  "pending_submission",
  "submission",
  "submitted",
  "skipped",
  "failed",
] as const;

export type ApplicationStatus = (typeof APPLICATION_STATUSES)[number];

export type ApprovalDecision = "approve" | "skip";

export type QueueStatusCounts = Record<ApplicationStatus, number>;

export interface QueueStatusResponse {
  total: number;
  counts: QueueStatusCounts;
}

export interface ListingSummary {
  job_id: string;
  title: string;
  company: string;
  apply_url: string;
  posted_at: string;
  source: string;
  location: string | null;
  work_mode: string | null;
  salary_min: number | null;
  salary_max: number | null;
  currency: string | null;
  canonical_key: string;
}

export interface ApplicationSummary {
  application_id: string;
  status: ApplicationStatus;
  claimed_by: string | null;
  approval_decision: ApprovalDecision | null;
  error: string | null;
  listing: ListingSummary;
  fit_score: number | null;
  embedding_similarity: number | null;
  provenance_passed: boolean | null;
  used_fallback: boolean | null;
  ats_adapter: string | null;
}

export interface ApplicationsPageResponse {
  total: number;
  limit: number;
  offset: number;
  items: ApplicationSummary[];
}

export interface ListApplicationsParams {
  statuses?: readonly ApplicationStatus[];
  source?: string;
  q?: string;
  limit?: number;
  offset?: number;
}

export interface ApiErrorEnvelope {
  error: {
    code: string;
    message: string;
    details?: Record<string, unknown>;
  };
}

export interface CockpitClient {
  getQueueStatus(signal?: AbortSignal): Promise<QueueStatusResponse>;
  listApplications(
    params?: ListApplicationsParams,
    signal?: AbortSignal,
  ): Promise<ApplicationsPageResponse>;
}
