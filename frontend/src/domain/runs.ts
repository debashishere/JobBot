import type {
  ActiveRunState,
  ApplicationUpdatedEvent,
  CockpitSseEvent,
  DiscoverRunPayload,
  DiscoverySourceCompletedEvent,
  EvalRunPayload,
  HandoffRequiredEvent,
  HandoffResolvedEvent,
  HeartbeatEvent,
  PipelineRunPayload,
  RunFinishedEvent,
  RunKind,
  RunStartedEvent,
  SubmitRunPayload,
  SubmissionMode,
} from "../api/types";

export interface RunOptionsState {
  perSourceLimit: string;
  skipDiscover: boolean;
  limit: string;
  mode: SubmissionMode;
  headless: boolean;
  dryRunSubmit: boolean;
}

export const DEFAULT_RUN_OPTIONS: RunOptionsState = {
  perSourceLimit: "",
  skipDiscover: false,
  limit: "",
  mode: "stop_before_submit",
  headless: false,
  dryRunSubmit: false,
};

function parsePositiveInt(raw: string): number | null {
  const trimmed = raw.trim();
  if (!trimmed) {
    return null;
  }
  const parsed = Number(trimmed);
  if (!Number.isInteger(parsed) || parsed <= 0) {
    return null;
  }
  return parsed;
}

export function buildDiscoverPayload(
  options: RunOptionsState,
): DiscoverRunPayload {
  return {
    per_source_limit: parsePositiveInt(options.perSourceLimit),
  };
}

export function buildPipelinePayload(
  options: RunOptionsState,
): PipelineRunPayload {
  return {
    skip_discover: options.skipDiscover,
    limit: parsePositiveInt(options.limit),
  };
}

export function buildSubmitPayload(
  options: RunOptionsState,
): SubmitRunPayload {
  return {
    mode: options.mode,
    limit: parsePositiveInt(options.limit),
    headless: options.headless,
  };
}

export function buildEvalPayload(options: RunOptionsState): EvalRunPayload {
  return {
    limit: parsePositiveInt(options.limit),
    skip_discover: options.skipDiscover,
    dry_run_submit: options.dryRunSubmit,
    headless: options.headless,
  };
}

export function requiresLiveSubmitConfirmation(
  options: RunOptionsState,
): boolean {
  return options.mode === "live";
}

export function isRunLocked(
  activeRun: ActiveRunState | null,
  startingRun: boolean,
): boolean {
  return startingRun || activeRun !== null;
}

const KNOWN_SSE_EVENT_TYPES = new Set([
  "run_started",
  "discovery_source_completed",
  "application_updated",
  "handoff_required",
  "handoff_resolved",
  "run_finished",
  "heartbeat",
]);

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function parseSseEvent(
  eventName: string,
  rawData: string,
): CockpitSseEvent | null {
  if (!KNOWN_SSE_EVENT_TYPES.has(eventName)) {
    return null;
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(rawData);
  } catch {
    return null;
  }
  if (!isRecord(parsed)) {
    return null;
  }

  switch (eventName) {
    case "run_started":
      return { type: "run_started", data: parsed as unknown as RunStartedEvent };
    case "discovery_source_completed":
      return {
        type: "discovery_source_completed",
        data: parsed as unknown as DiscoverySourceCompletedEvent,
      };
    case "application_updated":
      return {
        type: "application_updated",
        data: parsed as unknown as ApplicationUpdatedEvent,
      };
    case "handoff_required":
      return {
        type: "handoff_required",
        data: parsed as unknown as HandoffRequiredEvent,
      };
    case "handoff_resolved":
      return {
        type: "handoff_resolved",
        data: parsed as unknown as HandoffResolvedEvent,
      };
    case "run_finished":
      return { type: "run_finished", data: parsed as unknown as RunFinishedEvent };
    case "heartbeat":
      return { type: "heartbeat", data: parsed as unknown as HeartbeatEvent };
    default:
      return null;
  }
}

function readNum(obj: Record<string, unknown> | null | undefined, key: string): number {
  const val = obj?.[key];
  return typeof val === "number" && Number.isFinite(val) ? val : 0;
}

function formatRunKindLabel(kind: RunKind): string {
  switch (kind) {
    case "discover":
      return "Discover";
    case "pipeline":
      return "Pipeline";
    case "submit":
      return "Submit";
    case "eval":
      return "Eval";
  }
}

export function formatRunSummary(
  kind: RunKind,
  status: "completed" | "failed",
  summary?: Record<string, unknown> | null,
  error?: string | null,
): string {
  const label = formatRunKindLabel(kind);
  if (status === "failed") {
    return error ? `${label} failed: ${error}` : `${label} failed`;
  }
  if (!summary) {
    return `${label} completed`;
  }

  switch (kind) {
    case "discover": {
      const discovered = readNum(summary, "total_discovered");
      const enqueued = readNum(summary, "total_enqueued");
      const deduplicated = readNum(summary, "total_deduplicated");
      const stale = readNum(summary, "total_filtered_stale");
      return `${label} completed: ${discovered} discovered, ${enqueued} enqueued, ${deduplicated} deduplicated, ${stale} stale`;
    }
    case "pipeline": {
      const matched = readNum(summary, "matched");
      const tailored = readNum(summary, "tailored");
      const awaiting = readNum(summary, "awaiting_approval");
      const autoApproved = readNum(summary, "auto_approved");
      return `${label} completed: ${matched} matched, ${tailored} tailored, ${awaiting} awaiting approval, ${autoApproved} auto-approved`;
    }
    case "submit": {
      const submitted = readNum(summary, "submitted");
      const paused = readNum(summary, "pre_submit_paused");
      const failed = readNum(summary, "failed");
      return `${label} completed: ${submitted} submitted, ${paused} pre-submit paused, ${failed} failed`;
    }
    case "eval": {
      if (typeof summary.total_applications === "number") {
        return `${label} completed: ${summary.total_applications} applications evaluated`;
      }
      if (isRecord(summary.pipeline)) {
        const matched = readNum(summary.pipeline, "matched");
        const tailored = readNum(summary.pipeline, "tailored");
        const awaiting = readNum(summary.pipeline, "awaiting_approval");
        return `${label} completed: ${matched} matched, ${tailored} tailored, ${awaiting} awaiting approval`;
      }
      return `${label} completed`;
    }
  }
}
