import type {
  ApiErrorEnvelope,
  ApplicationDetail,
  ApplicationsPageResponse,
  ApplicationSummary,
  ApprovalDecision,
  CockpitClient,
  CockpitConfigResponse,
  DiscoverRunPayload,
  DoctorReportResponse,
  DoctorRequestPayload,
  EvalRunPayload,
  HandoffResolvePayload,
  HandoffResolveResponse,
  HealthResponse,
  ListApplicationsParams,
  PipelineRunPayload,
  QueueStatusResponse,
  RetryApplicationPayload,
  RunAcceptedResponse,
  SubmitRunPayload,
} from "./types";

export class CockpitApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: Record<string, unknown>;

  constructor(
    status: number,
    code: string,
    message: string,
    details: Record<string, unknown> = {},
  ) {
    super(message);
    this.name = "CockpitApiError";
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

export interface CockpitClientOptions {
  baseUrl?: string;
  fetchFn?: typeof fetch;
}

function isApiErrorEnvelope(value: unknown): value is ApiErrorEnvelope {
  if (typeof value !== "object" || value === null || !("error" in value)) {
    return false;
  }
  const err = (value as { error: unknown }).error;
  return (
    typeof err === "object" &&
    err !== null &&
    typeof (err as { code?: unknown }).code === "string" &&
    typeof (err as { message?: unknown }).message === "string"
  );
}

function buildApplicationsUrl(
  baseUrl: string,
  params: ListApplicationsParams = {},
): string {
  const search = new URLSearchParams();
  if (params.statuses) {
    for (const status of params.statuses) {
      search.append("status", status);
    }
  }
  const source = params.source?.trim();
  if (source) {
    search.set("source", source);
  }
  const q = params.q?.trim();
  if (q) {
    search.set("q", q);
  }
  if (params.limit !== undefined) {
    search.set("limit", String(params.limit));
  }
  if (params.offset !== undefined) {
    search.set("offset", String(params.offset));
  }
  const qs = search.toString();
  return `${baseUrl}/api/applications${qs ? `?${qs}` : ""}`;
}

export function createCockpitClient(
  options: CockpitClientOptions = {},
): CockpitClient {
  const baseUrl = (options.baseUrl ?? "").replace(/\/+$/, "");
  const fetchImpl = options.fetchFn ?? ((...args: Parameters<typeof fetch>) => fetch(...args));

  async function throwApiError(response: Response): Promise<never> {
    let body: unknown = null;
    try {
      body = await response.json();
    } catch {
      body = null;
    }
    if (isApiErrorEnvelope(body)) {
      throw new CockpitApiError(
        response.status,
        body.error.code,
        body.error.message,
        body.error.details ?? {},
      );
    }
    throw new CockpitApiError(
      response.status,
      "http_error",
      response.statusText || `HTTP ${response.status}`,
    );
  }

  async function requestJson<T>(
    path: string,
    options: {
      method?: "GET" | "POST";
      body?: unknown;
      signal?: AbortSignal;
    } = {},
  ): Promise<T> {
    const headers: Record<string, string> = { Accept: "application/json" };
    let serializedBody: string | undefined;
    if (options.body !== undefined) {
      headers["Content-Type"] = "application/json";
      serializedBody = JSON.stringify(options.body);
    }
    const response = await fetchImpl(`${baseUrl}${path}`, {
      method: options.method ?? "GET",
      headers,
      body: serializedBody,
      signal: options.signal,
    });
    if (!response.ok) {
      await throwApiError(response);
    }
    return (await response.json()) as T;
  }

  return {
    getQueueStatus(signal?: AbortSignal): Promise<QueueStatusResponse> {
      return requestJson<QueueStatusResponse>("/api/queue/status", { signal });
    },
    listApplications(
      params?: ListApplicationsParams,
      signal?: AbortSignal,
    ): Promise<ApplicationsPageResponse> {
      return requestJson<ApplicationsPageResponse>(
        buildApplicationsUrl("", params),
        { signal },
      );
    },
    getApplication(
      applicationId: string,
      signal?: AbortSignal,
    ): Promise<ApplicationDetail> {
      return requestJson<ApplicationDetail>(
        `/api/applications/${encodeURIComponent(applicationId)}`,
        { signal },
      );
    },
    submitApproval(
      applicationId: string,
      decision: ApprovalDecision,
      signal?: AbortSignal,
    ): Promise<ApplicationSummary> {
      return requestJson<ApplicationSummary>(
        `/api/applications/${encodeURIComponent(applicationId)}/approval`,
        {
          method: "POST",
          body: { decision },
          signal,
        },
      );
    },
    retryApplication(
      applicationId: string,
      payload: RetryApplicationPayload,
      signal?: AbortSignal,
    ): Promise<ApplicationSummary> {
      return requestJson<ApplicationSummary>(
        `/api/applications/${encodeURIComponent(applicationId)}/retry`,
        {
          method: "POST",
          body: payload,
          signal,
        },
      );
    },
    async getArtifactText(
      applicationId: string,
      artifactName: string,
      signal?: AbortSignal,
    ): Promise<string> {
      const response = await fetchImpl(
        `${baseUrl}/api/applications/${encodeURIComponent(applicationId)}/artifacts/${encodeURIComponent(artifactName)}`,
        {
          method: "GET",
          headers: { Accept: "text/plain, application/json, */*" },
          signal,
        },
      );
      if (!response.ok) {
        await throwApiError(response);
      }
      return response.text();
    },
    getHealth(signal?: AbortSignal): Promise<HealthResponse> {
      return requestJson<HealthResponse>("/api/health", { signal });
    },
    runDoctor(
      payload: DoctorRequestPayload = {},
      signal?: AbortSignal,
    ): Promise<DoctorReportResponse> {
      return requestJson<DoctorReportResponse>("/api/doctor", {
        method: "POST",
        body: payload,
        signal,
      });
    },
    getConfig(signal?: AbortSignal): Promise<CockpitConfigResponse> {
      return requestJson<CockpitConfigResponse>("/api/config", { signal });
    },
    startDiscoverRun(
      payload: DiscoverRunPayload = {},
      signal?: AbortSignal,
    ): Promise<RunAcceptedResponse> {
      return requestJson<RunAcceptedResponse>("/api/runs/discover", {
        method: "POST",
        body: payload,
        signal,
      });
    },
    startPipelineRun(
      payload: PipelineRunPayload = {},
      signal?: AbortSignal,
    ): Promise<RunAcceptedResponse> {
      return requestJson<RunAcceptedResponse>("/api/runs/pipeline", {
        method: "POST",
        body: payload,
        signal,
      });
    },
    startSubmitRun(
      payload: SubmitRunPayload = {},
      signal?: AbortSignal,
    ): Promise<RunAcceptedResponse> {
      return requestJson<RunAcceptedResponse>("/api/runs/submit", {
        method: "POST",
        body: payload,
        signal,
      });
    },
    startEvalRun(
      payload: EvalRunPayload = {},
      signal?: AbortSignal,
    ): Promise<RunAcceptedResponse> {
      return requestJson<RunAcceptedResponse>("/api/runs/eval", {
        method: "POST",
        body: payload,
        signal,
      });
    },
    resolveHandoff(
      payload: HandoffResolvePayload,
      signal?: AbortSignal,
    ): Promise<HandoffResolveResponse> {
      return requestJson<HandoffResolveResponse>("/api/runs/current/handoff", {
        method: "POST",
        body: payload,
        signal,
      });
    },
  };
}
