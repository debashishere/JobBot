import type {
  ApiErrorEnvelope,
  ApplicationsPageResponse,
  CockpitClient,
  ListApplicationsParams,
  QueueStatusResponse,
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

  async function requestJson<T>(path: string, signal?: AbortSignal): Promise<T> {
    const response = await fetchImpl(`${baseUrl}${path}`, {
      headers: { Accept: "application/json" },
      signal,
    });
    if (!response.ok) {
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
    return (await response.json()) as T;
  }

  return {
    getQueueStatus(signal?: AbortSignal): Promise<QueueStatusResponse> {
      return requestJson<QueueStatusResponse>("/api/queue/status", signal);
    },
    listApplications(
      params?: ListApplicationsParams,
      signal?: AbortSignal,
    ): Promise<ApplicationsPageResponse> {
      return requestJson<ApplicationsPageResponse>(
        buildApplicationsUrl("", params),
        signal,
      );
    },
  };
}
