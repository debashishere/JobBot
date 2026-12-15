import { describe, expect, it } from "vitest";
import {
  DEFAULT_RUN_OPTIONS,
  buildDiscoverPayload,
  buildEvalPayload,
  buildPipelinePayload,
  buildSubmitPayload,
  formatRunSummary,
  isRunLocked,
  parseSseEvent,
  requiresLiveSubmitConfirmation,
} from "./runs";

describe("runs domain", () => {
  it("provides safe defaults and builds typed request payloads for each RunKind", () => {
    expect(DEFAULT_RUN_OPTIONS).toEqual({
      perSourceLimit: "",
      skipDiscover: false,
      limit: "",
      mode: "stop_before_submit",
      headless: false,
      dryRunSubmit: false,
    });

    expect(buildDiscoverPayload(DEFAULT_RUN_OPTIONS)).toEqual({
      per_source_limit: null,
    });
    expect(
      buildDiscoverPayload({ ...DEFAULT_RUN_OPTIONS, perSourceLimit: "5" }),
    ).toEqual({
      per_source_limit: 5,
    });
    expect(
      buildDiscoverPayload({ ...DEFAULT_RUN_OPTIONS, perSourceLimit: "0" }),
    ).toEqual({
      per_source_limit: null,
    });

    expect(buildPipelinePayload(DEFAULT_RUN_OPTIONS)).toEqual({
      skip_discover: false,
      limit: null,
    });
    expect(
      buildPipelinePayload({
        ...DEFAULT_RUN_OPTIONS,
        skipDiscover: true,
        limit: "10",
      }),
    ).toEqual({
      skip_discover: true,
      limit: 10,
    });

    expect(buildSubmitPayload(DEFAULT_RUN_OPTIONS)).toEqual({
      mode: "stop_before_submit",
      limit: null,
      headless: false,
    });
    expect(
      buildSubmitPayload({
        ...DEFAULT_RUN_OPTIONS,
        mode: "live",
        limit: "3",
        headless: true,
      }),
    ).toEqual({
      mode: "live",
      limit: 3,
      headless: true,
    });

    expect(buildEvalPayload(DEFAULT_RUN_OPTIONS)).toEqual({
      limit: null,
      skip_discover: false,
      dry_run_submit: false,
      headless: false,
    });
    expect(
      buildEvalPayload({
        ...DEFAULT_RUN_OPTIONS,
        limit: "2",
        skipDiscover: true,
        dryRunSubmit: true,
        headless: true,
      }),
    ).toEqual({
      limit: 2,
      skip_discover: true,
      dry_run_submit: true,
      headless: true,
    });
  });

  it("gates live submission confirmation and computes single-active-run lock state", () => {
    expect(requiresLiveSubmitConfirmation(DEFAULT_RUN_OPTIONS)).toBe(false);
    expect(
      requiresLiveSubmitConfirmation({ ...DEFAULT_RUN_OPTIONS, mode: "live" }),
    ).toBe(true);

    expect(isRunLocked(null, false)).toBe(false);
    expect(isRunLocked(null, true)).toBe(true);
    expect(
      isRunLocked(
        {
          run_id: "run_1",
          kind: "pipeline",
          started_at: "2026-12-15T18:00:00Z",
          pending_handoff: null,
        },
        false,
      ),
    ).toBe(true);
  });

  it("parses known /api/events payloads and ignores malformed JSON or unknown event types", () => {
    expect(
      parseSseEvent(
        "discovery_source_completed",
        JSON.stringify({
          run_id: "run_1",
          source: "greenhouse:acme",
          discovered: 5,
          enqueued: 3,
          deduplicated: 1,
          filtered_stale: 1,
          error: null,
        }),
      ),
    ).toEqual({
      type: "discovery_source_completed",
      data: {
        run_id: "run_1",
        source: "greenhouse:acme",
        discovered: 5,
        enqueued: 3,
        deduplicated: 1,
        filtered_stale: 1,
        error: null,
      },
    });

    expect(
      parseSseEvent(
        "application_updated",
        JSON.stringify({
          application_id: "app-1",
          stage: "tailoring",
          status: "awaiting_approval",
          detail: null,
        }),
      ),
    ).toEqual({
      type: "application_updated",
      data: {
        application_id: "app-1",
        stage: "tailoring",
        status: "awaiting_approval",
        detail: null,
      },
    });

    expect(parseSseEvent("run_started", "{not-json")).toBeNull();
    expect(parseSseEvent("unknown_event", '{"ok":true}')).toBeNull();
  });

  it("formats concise run completion and failure summaries across all run kinds", () => {
    expect(
      formatRunSummary("discover", "completed", {
        total_discovered: 12,
        total_enqueued: 4,
        total_deduplicated: 5,
        total_filtered_stale: 3,
        total_errors: 0,
      }),
    ).toBe("Discover completed: 12 discovered, 4 enqueued, 5 deduplicated, 3 stale");

    expect(
      formatRunSummary("pipeline", "completed", {
        matched: 4,
        tailored: 3,
        awaiting_approval: 2,
        auto_approved: 1,
        failed: 0,
      }),
    ).toBe(
      "Pipeline completed: 4 matched, 3 tailored, 2 awaiting approval, 1 auto-approved",
    );

    expect(
      formatRunSummary("submit", "completed", {
        claimed: 2,
        submitted: 1,
        pre_submit_paused: 1,
        skipped: 0,
        failed: 0,
      }),
    ).toBe("Submit completed: 1 submitted, 1 pre-submit paused, 0 failed");

    expect(
      formatRunSummary("eval", "completed", {
        total_applications: 3,
      }),
    ).toBe("Eval completed: 3 applications evaluated");

    expect(
      formatRunSummary(
        "pipeline",
        "failed",
        null,
        "ProviderError: OpenAI timeout",
      ),
    ).toBe("Pipeline failed: ProviderError: OpenAI timeout");
  });
});
