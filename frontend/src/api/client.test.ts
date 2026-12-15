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
});
