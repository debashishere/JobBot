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

export const REQUEUE_SOURCE_STATUSES = ["failed", "submission"] as const;

export type RequeueSourceStatus = (typeof REQUEUE_SOURCE_STATUSES)[number];

export const REQUEUE_TARGET_STATUSES = [
  "pending_matching",
  "pending_tailoring",
  "pending_submission",
] as const;

export type RequeueTargetStatus = (typeof REQUEUE_TARGET_STATUSES)[number];

export interface RetryApplicationPayload {
  target_status: RequeueTargetStatus;
  detail?: string;
  confirm_submission_requeue?: boolean;
}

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

export interface ListingDetail extends ListingSummary {
  description: string;
}

export interface MatchAssessmentDetail {
  hard_constraint_rejections: string[];
  embedding_similarity: number | null;
  top_bullet_ids: string[];
  fit_score: number | null;
  missing_must_haves: string[];
  matching_highlights: string[];
  skipped_reason: string | null;
}

export interface ProvenanceReportDetail {
  passed: boolean;
  violations: string[];
  fallback_bullet_ids: string[];
  retries: number;
  used_fallback: boolean;
}

export interface TailoredPackageDetail {
  resume_pdf_url: string;
  cover_letter_pdf_url: string;
  cover_letter_txt_url: string;
  package_json_url: string;
  provenance_report: ProvenanceReportDetail;
  kept_bullet_ids: string[];
  trimmed_bullet_ids: string[];
  auto_approved: boolean;
  auto_approved_reason: string | null;
}

export interface SubmissionOutcomeDetail {
  ats_adapter: string;
  mode: string;
  final_url: string | null;
  confirmation_text: string | null;
  submitted_at: string | null;
  confirmation_screenshot_url: string | null;
  pre_submit_screenshot_url: string | null;
}

export interface AuditHistoryEntry {
  stage: string | null;
  status: ApplicationStatus;
  detail: string | null;
  created_at: string | null;
}

export interface ApplicationDetail {
  application_id: string;
  status: ApplicationStatus;
  claimed_by: string | null;
  approval_decision: ApprovalDecision | null;
  error: string | null;
  listing: ListingDetail;
  match_assessment: MatchAssessmentDetail | null;
  tailored_package: TailoredPackageDetail | null;
  submission_outcome: SubmissionOutcomeDetail | null;
  audit_history: AuditHistoryEntry[];
  available_artifacts: string[];
}

export interface CockpitClient {
  getQueueStatus(signal?: AbortSignal): Promise<QueueStatusResponse>;
  listApplications(
    params?: ListApplicationsParams,
    signal?: AbortSignal,
  ): Promise<ApplicationsPageResponse>;
  getApplication(
    applicationId: string,
    signal?: AbortSignal,
  ): Promise<ApplicationDetail>;
  submitApproval(
    applicationId: string,
    decision: ApprovalDecision,
    signal?: AbortSignal,
  ): Promise<ApplicationSummary>;
  retryApplication(
    applicationId: string,
    payload: RetryApplicationPayload,
    signal?: AbortSignal,
  ): Promise<ApplicationSummary>;
  getArtifactText(
    applicationId: string,
    artifactName: string,
    signal?: AbortSignal,
  ): Promise<string>;
}
