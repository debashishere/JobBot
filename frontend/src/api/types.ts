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

export type RunKind = "discover" | "pipeline" | "submit" | "eval";

export type SubmissionMode = "stop_before_submit" | "live";

export interface PendingHandoff {
  run_id: string;
  application_id: string;
  title: string;
  company: string;
  current_url: string | null;
  reason: string;
  missing_fields: string[];
  mode: SubmissionMode;
}

export interface ActiveRunState {
  run_id: string;
  kind: RunKind;
  started_at: string;
  pending_handoff: PendingHandoff | null;
}

export interface HealthResponse {
  status: string;
  active_run: ActiveRunState | null;
  pending_handoff: PendingHandoff | null;
}

export interface DiscoverRunPayload {
  per_source_limit?: number | null;
}

export interface PipelineRunPayload {
  skip_discover?: boolean;
  limit?: number | null;
}

export interface SubmitRunPayload {
  mode?: SubmissionMode;
  limit?: number | null;
  headless?: boolean;
}

export interface EvalRunPayload {
  limit?: number | null;
  skip_discover?: boolean;
  dry_run_submit?: boolean;
  headless?: boolean;
}

export interface RunAcceptedResponse {
  run_id: string;
  kind: RunKind;
}

export type HandoffDecision = "submitted" | "skip" | "fail";

export interface HandoffResolvePayload {
  application_id: string;
  decision: HandoffDecision;
}

export interface HandoffResolveResponse {
  run_id: string;
  application_id: string;
  decision: HandoffDecision;
}

export interface RunStartedEvent {
  run_id: string;
  kind: RunKind;
  params: Record<string, unknown>;
}

export interface DiscoverySourceCompletedEvent {
  run_id: string;
  source: string;
  discovered: number;
  enqueued: number;
  deduplicated: number;
  filtered_stale: number;
  error: string | null;
}

export interface ApplicationUpdatedEvent {
  application_id: string;
  stage: string | null;
  status: ApplicationStatus;
  detail: string | null;
}

export type HandoffRequiredEvent = PendingHandoff;

export interface HandoffResolvedEvent {
  run_id: string;
  application_id: string;
  decision: HandoffDecision;
}

export interface RunFinishedEvent {
  run_id: string;
  kind: RunKind;
  status: "completed" | "failed";
  summary: Record<string, unknown> | null;
  error: string | null;
}

export interface HeartbeatEvent {
  ts: string;
}

export type DoctorCheckStatus = "pass" | "warn" | "fail";

export interface DoctorRequestPayload {
  check_providers?: boolean;
  check_sources?: boolean;
}

export interface DoctorCheck {
  name: string;
  status: DoctorCheckStatus;
  summary: string;
  remediation: string | null;
  latency_ms: number | null;
}

export interface DoctorSummary {
  passed: number;
  warned: number;
  failed: number;
}

export interface DoctorReportResponse {
  exit_code: number;
  summary: DoctorSummary;
  checks: DoctorCheck[];
}

export interface ConfigMatchingSettings {
  min_embedding_similarity: number;
  min_fit_score: number;
  top_k_bullets: number;
}

export interface ConfigEmbeddingProvider {
  provider: string;
  model: string;
  dimensions: number | null;
}

export interface ConfigLlmProvider {
  provider: string;
  model: string;
  api_key_env: string | null;
}

export interface ConfigSourceSummary {
  type: string;
  name: string;
  enabled: boolean;
}

export interface ConfigAutoApproveSettings {
  enabled: boolean;
  allowed_ats: string[];
  allowed_companies: string[];
  min_fit_score: number;
}

export interface CockpitConfigResponse {
  workspace_dir: string;
  profile_path: string;
  db_path: string;
  artifacts_dir: string;
  browser_profile_dir: string;
  max_age_days: number;
  matching: ConfigMatchingSettings;
  providers: {
    embedding: ConfigEmbeddingProvider;
    matching: ConfigLlmProvider;
    tailoring: ConfigLlmProvider;
  };
  sources: ConfigSourceSummary[];
  auto_approve: ConfigAutoApproveSettings;
}

export type CockpitSseEvent =
  | { type: "run_started"; data: RunStartedEvent }
  | { type: "discovery_source_completed"; data: DiscoverySourceCompletedEvent }
  | { type: "application_updated"; data: ApplicationUpdatedEvent }
  | { type: "handoff_required"; data: HandoffRequiredEvent }
  | { type: "handoff_resolved"; data: HandoffResolvedEvent }
  | { type: "run_finished"; data: RunFinishedEvent }
  | { type: "heartbeat"; data: HeartbeatEvent };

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
  getHealth(signal?: AbortSignal): Promise<HealthResponse>;
  runDoctor(
    payload?: DoctorRequestPayload,
    signal?: AbortSignal,
  ): Promise<DoctorReportResponse>;
  getConfig(signal?: AbortSignal): Promise<CockpitConfigResponse>;
  startDiscoverRun(
    payload?: DiscoverRunPayload,
    signal?: AbortSignal,
  ): Promise<RunAcceptedResponse>;
  startPipelineRun(
    payload?: PipelineRunPayload,
    signal?: AbortSignal,
  ): Promise<RunAcceptedResponse>;
  startSubmitRun(
    payload?: SubmitRunPayload,
    signal?: AbortSignal,
  ): Promise<RunAcceptedResponse>;
  startEvalRun(
    payload?: EvalRunPayload,
    signal?: AbortSignal,
  ): Promise<RunAcceptedResponse>;
  resolveHandoff(
    payload: HandoffResolvePayload,
    signal?: AbortSignal,
  ): Promise<HandoffResolveResponse>;
}
