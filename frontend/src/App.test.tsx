import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import type {
  ApplicationSummary,
  CockpitClient,
  QueueStatusCounts,
} from "./api/types";

function makeCounts(overrides: Partial<QueueStatusCounts> = {}): QueueStatusCounts {
  return {
    pending_matching: 0,
    matching: 0,
    pending_tailoring: 0,
    tailoring: 0,
    awaiting_approval: 0,
    pending_submission: 0,
    submission: 0,
    submitted: 0,
    skipped: 0,
    failed: 0,
    ...overrides,
  };
}

function makeApp(overrides: Partial<ApplicationSummary> & { application_id: string }): ApplicationSummary {
  const { application_id, listing: listingOverrides, ...rest } = overrides as Partial<ApplicationSummary> & {
    application_id: string;
    listing?: Partial<ApplicationSummary["listing"]>;
  };
  return {
    application_id,
    status: "awaiting_approval",
    claimed_by: null,
    approval_decision: null,
    error: null,
    fit_score: 0.91,
    embedding_similarity: 0.84,
    provenance_passed: true,
    used_fallback: false,
    ats_adapter: null,
    ...rest,
    listing: {
      job_id: `job-${application_id}`,
      title: "Senior Backend Engineer",
      company: "Acme Corp",
      apply_url: `https://boards.greenhouse.io/acme/jobs/${application_id}`,
      posted_at: "2026-12-15T10:00:00Z",
      source: "greenhouse",
      location: "San Francisco, CA",
      work_mode: "remote",
      salary_min: null,
      salary_max: null,
      currency: null,
      canonical_key: `url:boards.greenhouse.io/acme/jobs/${application_id}`,
      ...listingOverrides,
    },
  };
}

describe("Pipeline Cockpit App", () => {
  beforeEach(() => {
    window.history.replaceState({}, "", "/");
  });

  it("loads queue counts, renders all 6 Queue Bucket chips plus All, defaults to Needs Review when awaiting_approval > 0, and renders scannable rows", async () => {
    const counts = makeCounts({
      awaiting_approval: 2,
      pending_submission: 1,
      pending_matching: 3,
      failed: 1,
      submitted: 4,
      skipped: 5,
    });
    const reviewItems = [
      makeApp({
        application_id: "app-1",
        status: "awaiting_approval",
        fit_score: 0.91,
        listing: {
          title: "Senior Backend Engineer",
          company: "Acme Corp",
          source: "greenhouse",
          work_mode: "remote",
        } as ApplicationSummary["listing"],
      }),
      makeApp({
        application_id: "app-2",
        status: "awaiting_approval",
        fit_score: 0.84,
        listing: {
          title: "Staff Platform Engineer",
          company: "Northwind Labs",
          source: "lever",
          work_mode: "hybrid",
        } as ApplicationSummary["listing"],
      }),
    ];

    const client: CockpitClient = {
      getQueueStatus: vi.fn().mockResolvedValue({
        total: 16,
        counts,
      }),
      listApplications: vi.fn().mockResolvedValue({
        total: 2,
        limit: 25,
        offset: 0,
        items: reviewItems,
      }),
    };

    render(<App client={client} />);

    expect(
      await screen.findByRole("heading", { name: "Pipeline Cockpit" }),
    ).toBeInTheDocument();

    const list = await screen.findByRole("list", { name: "Applications" });

    const bucketsNav = screen.getByRole("navigation", { name: "Queue buckets" });
    const expectedChips: Array<[string, string]> = [
      ["All", "16"],
      ["Needs Review", "2"],
      ["Ready to Submit", "1"],
      ["In Progress", "3"],
      ["Failed", "1"],
      ["Submitted", "4"],
      ["Skipped", "5"],
    ];
    for (const [label, count] of expectedChips) {
      const chip = within(bucketsNav).getByRole("button", {
        name: new RegExp(`^${label}\\b`, "i"),
      });
      expect(chip).toHaveTextContent(count);
    }

    const needsReviewChip = within(bucketsNav).getByRole("button", {
      name: /Needs Review/i,
    });
    expect(needsReviewChip).toHaveAttribute("aria-pressed", "true");

    expect(client.listApplications).toHaveBeenCalledWith(
      expect.objectContaining({
        statuses: ["awaiting_approval"],
      }),
      expect.any(AbortSignal),
    );

    const rows = within(list).getAllByRole("listitem");
    expect(rows).toHaveLength(2);

    expect(rows[0]).toHaveTextContent("Senior Backend Engineer");
    expect(rows[0]).toHaveTextContent("Acme Corp");
    expect(rows[0]).toHaveTextContent("greenhouse");
    expect(rows[0]).toHaveTextContent("remote");
    expect(rows[0]).toHaveTextContent("91%");
    expect(rows[0]).toHaveTextContent(/Awaiting Approval/i);

    expect(rows[1]).toHaveTextContent("Staff Platform Engineer");
    expect(rows[1]).toHaveTextContent("Northwind Labs");
    expect(rows[1]).toHaveTextContent("lever");
    expect(rows[1]).toHaveTextContent("hybrid");
    expect(rows[1]).toHaveTextContent("84%");
  });

  it("falls back to All when awaiting_approval is 0 and renders collapsible bucket groups in priority order", async () => {
    const user = userEvent.setup();
    const counts = makeCounts({
      awaiting_approval: 0,
      pending_submission: 1,
      tailoring: 1,
      failed: 1,
      submitted: 1,
    });
    const items: ApplicationSummary[] = [
      makeApp({
        application_id: "app-sub",
        status: "submitted",
        listing: { title: "Submitted Role", company: "Delta" } as ApplicationSummary["listing"],
      }),
      makeApp({
        application_id: "app-fail",
        status: "failed",
        listing: { title: "Failed Role", company: "Gamma" } as ApplicationSummary["listing"],
      }),
      makeApp({
        application_id: "app-prog",
        status: "tailoring",
        listing: { title: "Tailoring Role", company: "Beta" } as ApplicationSummary["listing"],
      }),
      makeApp({
        application_id: "app-ready",
        status: "pending_submission",
        listing: { title: "Ready Role", company: "Alpha" } as ApplicationSummary["listing"],
      }),
    ];

    const client: CockpitClient = {
      getQueueStatus: vi.fn().mockResolvedValue({ total: 4, counts }),
      listApplications: vi.fn().mockResolvedValue({
        total: 4,
        limit: 25,
        offset: 0,
        items,
      }),
    };

    render(<App client={client} />);

    const readyToggle = await screen.findByRole("button", {
      name: /Ready to Submit/i,
      expanded: true,
    });
    expect(readyToggle).toBeInTheDocument();

    const bucketsNav = screen.getByRole("navigation", { name: "Queue buckets" });
    expect(within(bucketsNav).getByRole("button", { name: /^All\b/i })).toHaveAttribute(
      "aria-pressed",
      "true",
    );

    const groupsContainer = screen.getByTestId("bucket-groups");
    const groupRegions = within(groupsContainer).getAllByRole("region");
    expect(groupRegions.map((el) => el.getAttribute("aria-label"))).toEqual([
      "Ready to Submit",
      "In Progress",
      "Failed",
      "Submitted",
    ]);

    expect(screen.getByText("Ready Role")).toBeVisible();
    await user.click(readyToggle);
    expect(readyToggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText("Ready Role")).not.toBeInTheDocument();

    await user.click(readyToggle);
    expect(readyToggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("Ready Role")).toBeVisible();
  });

  it("supports text search, source filtering, pagination, and URL query-param persistence", async () => {
    const user = userEvent.setup();
    window.history.replaceState({}, "", "/?bucket=failed&q=acme&source=greenhouse");

    const counts = makeCounts({
      awaiting_approval: 2,
      failed: 30,
    });

    const listApplications = vi.fn<CockpitClient["listApplications"]>(
      async (params) => {
        if ((params?.offset ?? 0) >= 25) {
          return {
            total: 30,
            limit: 25,
            offset: 25,
            items: [
              makeApp({
                application_id: "app-p2",
                status: "failed",
                listing: {
                  title: "Page 2 Role",
                  company: "Acme Corp",
                  source: "greenhouse",
                  work_mode: "remote",
                } as ApplicationSummary["listing"],
              }),
            ],
          };
        }
        return {
          total: 30,
          limit: 25,
          offset: params?.offset ?? 0,
          items: [
            makeApp({
              application_id: "app-p1",
              status: "failed",
              listing: {
                title: "Page 1 Role",
                company: "Acme Corp",
                source: params?.source || "greenhouse",
                work_mode: "remote",
              } as ApplicationSummary["listing"],
            }),
          ],
        };
      },
    );

    const client: CockpitClient = {
      getQueueStatus: vi.fn().mockResolvedValue({ total: 32, counts }),
      listApplications,
    };

    render(<App client={client} />);

    // Hydrates bucket, q, and source from URL even though awaiting_approval > 0
    expect(await screen.findByText("Page 1 Role")).toBeInTheDocument();
    expect(listApplications).toHaveBeenCalledWith(
      {
        statuses: ["failed"],
        q: "acme",
        source: "greenhouse",
        limit: 25,
        offset: 0,
      },
      expect.any(AbortSignal),
    );

    const searchInput = screen.getByRole("searchbox", { name: /Search applications/i });
    expect(searchInput).toHaveValue("acme");

    const sourceSelect = screen.getByRole("combobox", { name: /Source filter/i });
    expect(sourceSelect).toHaveValue("greenhouse");

    // Pagination Next -> offset 25, then Previous -> offset 0
    const nextButton = screen.getByRole("button", { name: "Next" });
    const prevButton = screen.getByRole("button", { name: "Previous" });
    expect(prevButton).toBeDisabled();
    expect(nextButton).toBeEnabled();
    expect(screen.getByText(/Showing 1–1 of 30|Showing 1–25 of 30/)).toBeInTheDocument();

    await user.click(nextButton);
    expect(await screen.findByText("Page 2 Role")).toBeInTheDocument();
    expect(listApplications).toHaveBeenLastCalledWith(
      {
        statuses: ["failed"],
        q: "acme",
        source: "greenhouse",
        limit: 25,
        offset: 25,
      },
      expect.any(AbortSignal),
    );
    expect(screen.getByRole("button", { name: "Previous" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();

    // Changing source resets offset to 0 and updates URL query param
    await user.selectOptions(sourceSelect, "lever");
    expect(await screen.findByText("Page 1 Role")).toBeInTheDocument();
    expect(listApplications).toHaveBeenLastCalledWith(
      {
        statuses: ["failed"],
        q: "acme",
        source: "lever",
        limit: 25,
        offset: 0,
      },
      expect.any(AbortSignal),
    );
    expect(window.location.search).toBe("?bucket=failed&q=acme&source=lever");

    // Changing search text and switching bucket updates URL query params
    await user.clear(searchInput);
    await user.type(searchInput, "infra");
    const bucketsNav = screen.getByRole("navigation", { name: "Queue buckets" });
    await user.click(within(bucketsNav).getByRole("button", { name: /Needs Review/i }));

    expect(window.location.search).toBe("?bucket=needs_review&q=infra&source=lever");
    expect(listApplications).toHaveBeenLastCalledWith(
      {
        statuses: ["awaiting_approval"],
        q: "infra",
        source: "lever",
        limit: 25,
        offset: 0,
      },
      expect.any(AbortSignal),
    );
  });

  it("renders API error feedback when loading fails", async () => {
    const client: CockpitClient = {
      getQueueStatus: vi.fn().mockRejectedValue(new Error("Backend unreachable")),
      listApplications: vi.fn(),
    };

    render(<App client={client} />);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Backend unreachable");
  });
});
