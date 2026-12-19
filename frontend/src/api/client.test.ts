import { describe, expect, it, vi } from "vitest";
import { CockpitApiError, createCockpitClient } from "./client";

describe("createCockpitClient", () => {
  it("fetches queue status from /api/queue/status", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(
        JSON.stringify({
          total: 3,
          counts: {
            pending_matching: 0,
            matching: 0,
            pending_tailoring: 0,
            tailoring: 0,
            awaiting_approval: 2,
            pending_submission: 1,
            submission: 0,
            submitted: 0,
            skipped: 0,
            failed: 0,
          },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );

    const client = createCockpitClient({ fetchFn: fetchMock });
    const status = await client.getQueueStatus();

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0]?.[0]).toBe("/api/queue/status");
    expect(status.total).toBe(3);
    expect(status.counts.awaiting_approval).toBe(2);
    expect(status.counts.pending_submission).toBe(1);
  });

  it("serializes repeatable status, source, q, limit, and offset query parameters", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(
        JSON.stringify({
          total: 0,
          limit: 25,
          offset: 50,
          items: [],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );

    const client = createCockpitClient({ fetchFn: fetchMock });
    const page = await client.listApplications({
      statuses: ["pending_matching", "matching"],
      source: "greenhouse",
      q: "  backend ",
      limit: 25,
      offset: 50,
    });

    expect(page).toEqual({ total: 0, limit: 25, offset: 50, items: [] });
    const calledUrl = String(fetchMock.mock.calls[0]?.[0]);
    const parsed = new URL(calledUrl, "http://127.0.0.1:8765");
    expect(parsed.pathname).toBe("/api/applications");
    expect(parsed.searchParams.getAll("status")).toEqual(["pending_matching", "matching"]);
    expect(parsed.searchParams.get("source")).toBe("greenhouse");
    expect(parsed.searchParams.get("q")).toBe("backend");
    expect(parsed.searchParams.get("limit")).toBe("25");
    expect(parsed.searchParams.get("offset")).toBe("50");
  });

  it("parses structured ApiErrorEnvelope responses into CockpitApiError", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(
        JSON.stringify({
          error: {
            code: "validation_error",
            message: "Request validation failed.",
            details: { field: "limit" },
          },
        }),
        { status: 422, headers: { "Content-Type": "application/json" } },
      ),
    );

    const client = createCockpitClient({ fetchFn: fetchMock });

    await expect(client.listApplications({ limit: 0 })).rejects.toMatchObject({
      name: "CockpitApiError",
      status: 422,
      code: "validation_error",
      message: "Request validation failed.",
      details: { field: "limit" },
    });

    try {
      await client.listApplications({ limit: 0 });
    } catch (err) {
      expect(err).toBeInstanceOf(CockpitApiError);
    }
  });

  it("fetches application detail from /api/applications/{id}", async () => {
    const detailPayload = {
      application_id: "app-42",
      status: "awaiting_approval",
      claimed_by: null,
      approval_decision: null,
      error: null,
      listing: {
        job_id: "job-42",
        title: "Staff Backend Engineer",
        company: "Acme Corp",
        apply_url: "https://boards.greenhouse.io/acme/jobs/42",
        description: "Build Python and SQLite services.",
        posted_at: "2026-12-15T10:00:00Z",
        source: "greenhouse",
        location: "Remote",
        work_mode: "remote",
        salary_min: 180000,
        salary_max: 220000,
        currency: "USD",
        canonical_key: "url:boards.greenhouse.io/acme/jobs/42",
      },
      match_assessment: {
        hard_constraint_rejections: [],
        embedding_similarity: 0.87,
        top_bullet_ids: ["b1", "b2"],
        fit_score: 0.92,
        missing_must_haves: [],
        matching_highlights: ["Strong asyncio experience"],
        skipped_reason: null,
      },
      tailored_package: {
        resume_pdf_url: "/api/applications/app-42/artifacts/resume.pdf",
        cover_letter_pdf_url: "/api/applications/app-42/artifacts/cover_letter.pdf",
        cover_letter_txt_url: "/api/applications/app-42/artifacts/cover_letter.txt",
        package_json_url: "/api/applications/app-42/artifacts/package.json",
        provenance_report: {
          passed: true,
          violations: [],
          fallback_bullet_ids: [],
          retries: 0,
          used_fallback: false,
        },
        kept_bullet_ids: ["b1", "b2"],
        trimmed_bullet_ids: [],
        auto_approved: false,
        auto_approved_reason: null,
      },
      submission_outcome: null,
      audit_history: [
        {
          stage: "tailoring",
          status: "awaiting_approval",
          detail: "Ready for approval",
          created_at: "2026-12-15T10:05:00Z",
        },
      ],
      available_artifacts: ["resume.pdf", "cover_letter.pdf"],
    };

    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(JSON.stringify(detailPayload), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );

    const client = createCockpitClient({ fetchFn: fetchMock });
    const detail = await client.getApplication("app-42");

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0]?.[0]).toBe("/api/applications/app-42");
    expect(detail.application_id).toBe("app-42");
    expect(detail.listing.description).toBe("Build Python and SQLite services.");
    expect(detail.audit_history).toHaveLength(1);
  });

  it("posts approval decision to /api/applications/{id}/approval and parses API errors", async () => {
    const updatedSummary = {
      application_id: "app-42",
      status: "pending_submission",
      claimed_by: null,
      approval_decision: "approve",
      error: null,
      listing: {
        job_id: "job-42",
        title: "Staff Backend Engineer",
        company: "Acme Corp",
        apply_url: "https://boards.greenhouse.io/acme/jobs/42",
        posted_at: "2026-12-15T10:00:00Z",
        source: "greenhouse",
        location: "Remote",
        work_mode: "remote",
        salary_min: null,
        salary_max: null,
        currency: null,
        canonical_key: "url:boards.greenhouse.io/acme/jobs/42",
      },
      fit_score: 0.92,
      embedding_similarity: 0.87,
      provenance_passed: true,
      used_fallback: false,
      ats_adapter: null,
    };

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(JSON.stringify(updatedSummary), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: {
              code: "invalid_transition",
              message: "Cannot approve from pending_submission",
              details: {},
            },
          }),
          { status: 400, headers: { "Content-Type": "application/json" } },
        ),
      );

    const client = createCockpitClient({ fetchFn: fetchMock });
    const updated = await client.submitApproval("app-42", "approve");

    expect(updated.status).toBe("pending_submission");
    expect(updated.approval_decision).toBe("approve");
    expect(fetchMock.mock.calls[0]?.[0]).toBe("/api/applications/app-42/approval");
    expect(fetchMock.mock.calls[0]?.[1]).toMatchObject({
      method: "POST",
      body: JSON.stringify({ decision: "approve" }),
    });
    const headers = fetchMock.mock.calls[0]?.[1]?.headers as Record<string, string>;
    expect(headers["Content-Type"]).toBe("application/json");

    await expect(client.submitApproval("app-42", "skip")).rejects.toMatchObject({
      name: "CockpitApiError",
      status: 400,
      code: "invalid_transition",
      message: "Cannot approve from pending_submission",
    });
  });

  it("fetches text/JSON artifacts from /api/applications/{id}/artifacts/{name} and parses API errors", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response('{"summary":"Built systems"}', {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: {
              code: "artifact_not_found",
              message: "Artifact 'cover_letter.txt' not found for application app-42.",
              details: {},
            },
          }),
          { status: 404, headers: { "Content-Type": "application/json" } },
        ),
      );

    const client = createCockpitClient({ fetchFn: fetchMock });
    const text = await client.getArtifactText("app-42", "package.json");

    expect(text).toBe('{"summary":"Built systems"}');
    expect(fetchMock.mock.calls[0]?.[0]).toBe(
      "/api/applications/app-42/artifacts/package.json",
    );

    await expect(
      client.getArtifactText("app-42", "cover_letter.txt"),
    ).rejects.toMatchObject({
      name: "CockpitApiError",
      status: 404,
      code: "artifact_not_found",
      message: "Artifact 'cover_letter.txt' not found for application app-42.",
    });
  });

  it("posts retry request to /api/applications/{id}/retry and parses 409/400 API errors", async () => {
    const retriedSummary = {
      application_id: "app-42",
      status: "pending_submission",
      claimed_by: null,
      approval_decision: "approve",
      error: null,
      listing: {
        job_id: "job-42",
        title: "Staff Backend Engineer",
        company: "Acme Corp",
        apply_url: "https://boards.greenhouse.io/acme/jobs/42",
        posted_at: "2026-12-15T10:00:00Z",
        source: "greenhouse",
        location: "Remote",
        work_mode: "remote",
        salary_min: null,
        salary_max: null,
        currency: null,
        canonical_key: "url:boards.greenhouse.io/acme/jobs/42",
      },
      fit_score: 0.92,
      embedding_similarity: 0.87,
      provenance_passed: true,
      used_fallback: false,
      ats_adapter: "greenhouse",
    };

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(JSON.stringify(retriedSummary), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: {
              code: "submission_requeue_confirmation_required",
              message:
                "Requeuing a SUBMISSION record requires confirm_submission_requeue=true (ADR 0005).",
              details: {},
            },
          }),
          { status: 409, headers: { "Content-Type": "application/json" } },
        ),
      );

    const client = createCockpitClient({ fetchFn: fetchMock });
    const updated = await client.retryApplication("app-42", {
      target_status: "pending_submission",
      detail: "Requeued after fixing ATS selector",
      confirm_submission_requeue: true,
    });

    expect(updated.status).toBe("pending_submission");
    expect(updated.error).toBeNull();
    expect(fetchMock.mock.calls[0]?.[0]).toBe("/api/applications/app-42/retry");
    expect(fetchMock.mock.calls[0]?.[1]).toMatchObject({
      method: "POST",
      body: JSON.stringify({
        target_status: "pending_submission",
        detail: "Requeued after fixing ATS selector",
        confirm_submission_requeue: true,
      }),
    });
    const headers = fetchMock.mock.calls[0]?.[1]?.headers as Record<string, string>;
    expect(headers["Content-Type"]).toBe("application/json");

    await expect(
      client.retryApplication("app-42", {
        target_status: "pending_submission",
      }),
    ).rejects.toMatchObject({
      name: "CockpitApiError",
      status: 409,
      code: "submission_requeue_confirmation_required",
      message:
        "Requeuing a SUBMISSION record requires confirm_submission_requeue=true (ADR 0005).",
    });
  });

  it("fetches /api/health and triggers discover, pipeline, submit, and eval runs while surfacing 409 run_in_progress", async () => {
    const healthPayload = {
      status: "ok",
      active_run: {
        run_id: "run_20261215_001",
        kind: "submit",
        started_at: "2026-12-15T18:00:00Z",
        pending_handoff: {
          run_id: "run_20261215_001",
          application_id: "app-77",
          title: "Backend Engineer",
          company: "Acme Corp",
          current_url: "https://boards.greenhouse.io/acme/jobs/77",
          reason: "captcha",
          missing_fields: [],
          mode: "live",
        },
      },
      pending_handoff: {
        run_id: "run_20261215_001",
        application_id: "app-77",
        title: "Backend Engineer",
        company: "Acme Corp",
        current_url: "https://boards.greenhouse.io/acme/jobs/77",
        reason: "captcha",
        missing_fields: [],
        mode: "live",
      },
    };

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(JSON.stringify(healthPayload), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ run_id: "run_disc", kind: "discover" }), {
          status: 202,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ run_id: "run_pipe", kind: "pipeline" }), {
          status: 202,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ run_id: "run_sub", kind: "submit" }), {
          status: 202,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ run_id: "run_eval", kind: "eval" }), {
          status: 202,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: {
              code: "run_in_progress",
              message: "Another pipeline run (pipeline) is already active.",
              details: {
                active_run: {
                  run_id: "run_pipe",
                  kind: "pipeline",
                  started_at: "2026-12-15T18:01:00Z",
                  pending_handoff: null,
                },
              },
            },
          }),
          { status: 409, headers: { "Content-Type": "application/json" } },
        ),
      );

    const client = createCockpitClient({ fetchFn: fetchMock });

    const health = await client.getHealth();
    expect(health).toEqual(healthPayload);
    expect(fetchMock.mock.calls[0]?.[0]).toBe("/api/health");

    const disc = await client.startDiscoverRun({ per_source_limit: 5 });
    expect(disc).toEqual({ run_id: "run_disc", kind: "discover" });
    expect(fetchMock.mock.calls[1]?.[0]).toBe("/api/runs/discover");
    expect(fetchMock.mock.calls[1]?.[1]).toMatchObject({
      method: "POST",
      body: JSON.stringify({ per_source_limit: 5 }),
    });

    const pipe = await client.startPipelineRun({ skip_discover: true, limit: 10 });
    expect(pipe).toEqual({ run_id: "run_pipe", kind: "pipeline" });
    expect(fetchMock.mock.calls[2]?.[0]).toBe("/api/runs/pipeline");
    expect(fetchMock.mock.calls[2]?.[1]).toMatchObject({
      method: "POST",
      body: JSON.stringify({ skip_discover: true, limit: 10 }),
    });

    const sub = await client.startSubmitRun({
      mode: "stop_before_submit",
      limit: 3,
      headless: false,
    });
    expect(sub).toEqual({ run_id: "run_sub", kind: "submit" });
    expect(fetchMock.mock.calls[3]?.[0]).toBe("/api/runs/submit");
    expect(fetchMock.mock.calls[3]?.[1]).toMatchObject({
      method: "POST",
      body: JSON.stringify({
        mode: "stop_before_submit",
        limit: 3,
        headless: false,
      }),
    });

    const ev = await client.startEvalRun({
      limit: 2,
      skip_discover: false,
      dry_run_submit: true,
      headless: true,
    });
    expect(ev).toEqual({ run_id: "run_eval", kind: "eval" });
    expect(fetchMock.mock.calls[4]?.[0]).toBe("/api/runs/eval");
    expect(fetchMock.mock.calls[4]?.[1]).toMatchObject({
      method: "POST",
      body: JSON.stringify({
        limit: 2,
        skip_discover: false,
        dry_run_submit: true,
        headless: true,
      }),
    });

    await expect(client.startDiscoverRun({})).rejects.toMatchObject({
      name: "CockpitApiError",
      status: 409,
      code: "run_in_progress",
      message: "Another pipeline run (pipeline) is already active.",
      details: {
        active_run: {
          run_id: "run_pipe",
          kind: "pipeline",
          started_at: "2026-12-15T18:01:00Z",
          pending_handoff: null,
        },
      },
    });
  });

  it("posts handoff resolution to /api/runs/current/handoff and parses 409 no_pending_handoff", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            run_id: "run_sub",
            application_id: "app-77",
            decision: "submitted",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: {
              code: "no_pending_handoff",
              message: "No pending handoff for application app-77.",
              details: {},
            },
          }),
          { status: 409, headers: { "Content-Type": "application/json" } },
        ),
      );

    const client = createCockpitClient({ fetchFn: fetchMock });
    const result = await client.resolveHandoff({
      application_id: "app-77",
      decision: "submitted",
    });

    expect(result).toEqual({
      run_id: "run_sub",
      application_id: "app-77",
      decision: "submitted",
    });
    expect(fetchMock.mock.calls[0]?.[0]).toBe("/api/runs/current/handoff");
    expect(fetchMock.mock.calls[0]?.[1]).toMatchObject({
      method: "POST",
      body: JSON.stringify({
        application_id: "app-77",
        decision: "submitted",
      }),
    });

    await expect(
      client.resolveHandoff({
        application_id: "app-77",
        decision: "skip",
      }),
    ).rejects.toMatchObject({
      name: "CockpitApiError",
      status: 409,
      code: "no_pending_handoff",
      message: "No pending handoff for application app-77.",
    });
  });

  it("posts preflight options to /api/doctor and fetches sanitized /api/config", async () => {
    const doctorResponse = {
      exit_code: 1,
      summary: { passed: 5, warned: 1, failed: 1 },
      checks: [
        {
          name: "chromium",
          status: "pass",
          summary: "Playwright headless Chromium launched and closed cleanly",
          remediation: null,
          latency_ms: 412.5,
        },
        {
          name: "providers.matching",
          status: "fail",
          summary: "Missing OPENAI_API_KEY",
          remediation: "Export OPENAI_API_KEY before running matching.",
          latency_ms: 15.2,
        },
      ],
    };
    const configResponse = {
      workspace_dir: "/tmp/jobbot",
      profile_path: "/tmp/jobbot/master_profile.json",
      db_path: "/tmp/jobbot/.jobbot/jobbot.sqlite3",
      artifacts_dir: "/tmp/jobbot/.jobbot/artifacts",
      browser_profile_dir: "/tmp/jobbot/.jobbot/browser-profile",
      max_age_days: 14,
      matching: {
        min_embedding_similarity: 0.35,
        min_fit_score: 0.7,
        top_k_bullets: 8,
      },
      providers: {
        embedding: { provider: "ollama", model: "nomic-embed-text", dimensions: 768 },
        matching: { provider: "openai", model: "gpt-4o-mini", api_key_env: "OPENAI_API_KEY" },
        tailoring: { provider: "anthropic", model: "claude-3-5-sonnet-latest", api_key_env: "ANTHROPIC_API_KEY" },
      },
      sources: [
        { type: "greenhouse", name: "greenhouse:acme", enabled: true },
        { type: "rss", name: "local-rss", enabled: false },
      ],
      auto_approve: {
        enabled: false,
        allowed_ats: [],
        allowed_companies: [],
        min_fit_score: 0.85,
      },
    };

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(JSON.stringify(doctorResponse), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify(configResponse), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: {
              code: "doctor_failed",
              message: "Preflight execution failed.",
              details: {},
            },
          }),
          { status: 500, headers: { "Content-Type": "application/json" } },
        ),
      );

    const client = createCockpitClient({ fetchFn: fetchMock });
    const report = await client.runDoctor({
      check_providers: true,
      check_sources: false,
    });
    expect(report).toEqual(doctorResponse);
    expect(fetchMock.mock.calls[0]?.[0]).toBe("/api/doctor");
    expect(fetchMock.mock.calls[0]?.[1]).toMatchObject({
      method: "POST",
      body: JSON.stringify({ check_providers: true, check_sources: false }),
    });

    const cfg = await client.getConfig();
    expect(cfg).toEqual(configResponse);
    expect(fetchMock.mock.calls[1]?.[0]).toBe("/api/config");
    expect(fetchMock.mock.calls[1]?.[1]).toMatchObject({ method: "GET" });

    await expect(client.runDoctor()).rejects.toMatchObject({
      name: "CockpitApiError",
      status: 500,
      code: "doctor_failed",
      message: "Preflight execution failed.",
    });
  });
});
