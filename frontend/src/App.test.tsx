import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { CockpitApiError } from "./api/client";
import type {
  ApplicationDetail,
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

function makeDetail(
  overrides: Partial<ApplicationDetail> & { application_id: string },
): ApplicationDetail {
  const summary = makeApp(overrides);
  const { listing: listingOverrides, ...rest } = overrides;
  return {
    ...summary,
    match_assessment: {
      hard_constraint_rejections: [],
      embedding_similarity: 0.84,
      top_bullet_ids: ["b1", "b2"],
      fit_score: summary.fit_score,
      missing_must_haves: ["Kubernetes"],
      matching_highlights: ["Python asyncio", "SQLite"],
      skipped_reason: null,
    },
    tailored_package: {
      resume_pdf_url: `/api/applications/${summary.application_id}/artifacts/resume.pdf`,
      cover_letter_pdf_url: `/api/applications/${summary.application_id}/artifacts/cover_letter.pdf`,
      cover_letter_txt_url: `/api/applications/${summary.application_id}/artifacts/cover_letter.txt`,
      package_json_url: `/api/applications/${summary.application_id}/artifacts/package.json`,
      provenance_report: {
        passed: true,
        violations: [],
        fallback_bullet_ids: [],
        retries: 0,
        used_fallback: false,
      },
      kept_bullet_ids: ["b1", "b2"],
      trimmed_bullet_ids: ["b3"],
      auto_approved: false,
      auto_approved_reason: null,
    },
    submission_outcome: null,
    audit_history: [
      {
        stage: "matching",
        status: "pending_tailoring",
        detail: "Matched above threshold",
        created_at: "2026-12-15T10:01:00Z",
      },
      {
        stage: "tailoring",
        status: "awaiting_approval",
        detail: "Tailored package ready",
        created_at: "2026-12-15T10:02:00Z",
      },
    ],
    available_artifacts: ["resume.pdf", "cover_letter.pdf"],
    ...rest,
    listing: {
      ...summary.listing,
      description: "Build reliable Python pipelines and local-first tools.",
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
      getApplication: vi.fn(),
      submitApproval: vi.fn(),
      retryApplication: vi.fn(),
      getArtifactText: vi.fn(),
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
      getApplication: vi.fn(),
      submitApproval: vi.fn(),
      retryApplication: vi.fn(),
      getArtifactText: vi.fn(),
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
      getApplication: vi.fn(),
      submitApproval: vi.fn(),
      retryApplication: vi.fn(),
      getArtifactText: vi.fn(),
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
      getApplication: vi.fn(),
      submitApproval: vi.fn(),
      retryApplication: vi.fn(),
      getArtifactText: vi.fn(),
    };

    render(<App client={client} />);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Backend unreachable");
  });

  it("opens the contextual detail pane on row click or ?app=<id> hydration, syncs URL, shows sticky header & failed error banner, and closes cleanly", async () => {
    const user = userEvent.setup();
    window.history.replaceState({}, "", "/?bucket=all&app=app-fail");

    const counts = makeCounts({
      awaiting_approval: 1,
      failed: 1,
    });
    const items = [
      makeApp({
        application_id: "app-review",
        status: "awaiting_approval",
        listing: {
          title: "Senior Backend Engineer",
          company: "Acme Corp",
          apply_url: "https://boards.greenhouse.io/acme/jobs/review",
        } as ApplicationSummary["listing"],
      }),
      makeApp({
        application_id: "app-fail",
        status: "failed",
        error: "Submission timed out on CAPTCHA check",
        listing: {
          title: "Platform Engineer",
          company: "Northwind Labs",
          apply_url: "https://jobs.lever.co/northwind/fail",
        } as ApplicationSummary["listing"],
      }),
    ];

    const detailById: Record<string, ApplicationDetail> = {
      "app-review": makeDetail({
        application_id: "app-review",
        status: "awaiting_approval",
        listing: {
          title: "Senior Backend Engineer",
          company: "Acme Corp",
          apply_url: "https://boards.greenhouse.io/acme/jobs/review",
          description: "Review role description",
        } as ApplicationDetail["listing"],
      }),
      "app-fail": makeDetail({
        application_id: "app-fail",
        status: "failed",
        error: "Submission timed out on CAPTCHA check",
        listing: {
          title: "Platform Engineer",
          company: "Northwind Labs",
          apply_url: "https://jobs.lever.co/northwind/fail",
          description: "Failed role description",
        } as ApplicationDetail["listing"],
      }),
    };

    const getApplication = vi.fn<CockpitClient["getApplication"]>(async (id) => {
      return detailById[id];
    });

    const client: CockpitClient = {
      getQueueStatus: vi.fn().mockResolvedValue({ total: 2, counts }),
      listApplications: vi.fn().mockResolvedValue({
        total: 2,
        limit: 25,
        offset: 0,
        items,
      }),
      getApplication,
      submitApproval: vi.fn(),
      retryApplication: vi.fn(),
      getArtifactText: vi.fn(),
    };

    render(<App client={client} />);

    // Hydrated from ?app=app-fail on load
    const detailPane = await screen.findByRole("complementary", {
      name: "Application detail",
    });
    expect(getApplication).toHaveBeenCalledWith("app-fail", expect.any(AbortSignal));
    expect(
      await within(detailPane).findByRole("heading", { name: "Platform Engineer" }),
    ).toBeInTheDocument();
    expect(within(detailPane).getByText("Northwind Labs")).toBeInTheDocument();
    expect(within(detailPane).getByText("Failed")).toBeInTheDocument();
    const externalLink = within(detailPane).getByRole("link", {
      name: /Open posting/i,
    });
    expect(externalLink).toHaveAttribute(
      "href",
      "https://jobs.lever.co/northwind/fail",
    );
    expect(externalLink).toHaveAttribute("target", "_blank");
    expect(
      within(detailPane).getByText("Submission timed out on CAPTCHA check"),
    ).toBeInTheDocument();

    // Clicking another row opens it and updates ?app=<id>
    await user.click(screen.getByText("Senior Backend Engineer"));
    expect(getApplication).toHaveBeenCalledWith(
      "app-review",
      expect.any(AbortSignal),
    );
    expect(
      await within(detailPane).findByRole("heading", {
        name: "Senior Backend Engineer",
      }),
    ).toBeInTheDocument();
    expect(window.location.search).toBe("?bucket=all&app=app-review");
    expect(
      within(detailPane).queryByText("Submission timed out on CAPTCHA check"),
    ).not.toBeInTheDocument();

    // Closing the detail pane clears ?app= from URL
    await user.click(
      within(detailPane).getByRole("button", { name: /Close detail pane/i }),
    );
    expect(
      screen.queryByRole("complementary", { name: "Application detail" }),
    ).not.toBeInTheDocument();
    expect(window.location.search).toBe("?bucket=all");
  });

  it("renders list-formatted Overview sections and chronological History tab in the detail pane", async () => {
    const user = userEvent.setup();
    window.history.replaceState({}, "", "/?bucket=submitted&app=app-sub");

    const counts = makeCounts({ submitted: 1 });
    const submittedSummary = makeApp({
      application_id: "app-sub",
      status: "submitted",
      fit_score: 0.92,
      ats_adapter: "greenhouse",
      listing: {
        title: "Principal Systems Engineer",
        company: "Helios Labs",
        source: "greenhouse",
        work_mode: "remote",
        location: "New York, NY",
      } as ApplicationSummary["listing"],
    });

    const submittedDetail = makeDetail({
      application_id: "app-sub",
      status: "submitted",
      match_assessment: {
        hard_constraint_rejections: [],
        embedding_similarity: 0.88,
        top_bullet_ids: ["b1", "b2"],
        fit_score: 0.92,
        missing_must_haves: ["Rust"],
        matching_highlights: ["Distributed SQLite", "Async Python"],
        skipped_reason: null,
      },
      tailored_package: {
        resume_pdf_url: "/api/applications/app-sub/artifacts/resume.pdf",
        cover_letter_pdf_url:
          "/api/applications/app-sub/artifacts/cover_letter.pdf",
        cover_letter_txt_url:
          "/api/applications/app-sub/artifacts/cover_letter.txt",
        package_json_url: "/api/applications/app-sub/artifacts/package.json",
        provenance_report: {
          passed: true,
          violations: [],
          fallback_bullet_ids: [],
          retries: 1,
          used_fallback: false,
        },
        kept_bullet_ids: ["b1", "b2"],
        trimmed_bullet_ids: ["b4"],
        auto_approved: true,
        auto_approved_reason: "trusted_ats:greenhouse",
      },
      submission_outcome: {
        ats_adapter: "greenhouse",
        mode: "live",
        final_url: "https://boards.greenhouse.io/helios/confirmation",
        confirmation_text: "Application received!",
        submitted_at: "2026-12-15T12:30:00Z",
        confirmation_screenshot_url:
          "/api/applications/app-sub/artifacts/confirmation.png",
        pre_submit_screenshot_url: null,
      },
      audit_history: [
        {
          stage: "matching",
          status: "pending_tailoring",
          detail: "Fit score 0.92 passed threshold",
          created_at: "2026-12-15T10:05:00Z",
        },
        {
          stage: "submission",
          status: "submitted",
          detail: "Submitted via Greenhouse adapter",
          created_at: "2026-12-15T12:30:00Z",
        },
      ],
      listing: {
        title: "Principal Systems Engineer",
        company: "Helios Labs",
        location: "New York, NY",
        work_mode: "remote",
        description: "Own core storage and async pipeline runtime.",
      } as ApplicationDetail["listing"],
    });

    const client: CockpitClient = {
      getQueueStatus: vi.fn().mockResolvedValue({ total: 1, counts }),
      listApplications: vi.fn().mockResolvedValue({
        total: 1,
        limit: 25,
        offset: 0,
        items: [submittedSummary],
      }),
      getApplication: vi.fn().mockResolvedValue(submittedDetail),
      submitApproval: vi.fn(),
      retryApplication: vi.fn(),
      getArtifactText: vi.fn(),
    };

    render(<App client={client} />);

    const detailPane = await screen.findByRole("complementary", {
      name: "Application detail",
    });

    const overviewTab = await within(detailPane).findByRole("tab", {
      name: "Overview",
    });
    const historyTab = within(detailPane).getByRole("tab", {
      name: "History",
    });
    expect(overviewTab).toHaveAttribute("aria-selected", "true");
    expect(historyTab).toHaveAttribute("aria-selected", "false");

    const matchSection = within(detailPane).getByRole("region", {
      name: "Match Assessment",
    });
    expect(matchSection).toHaveTextContent("92%");
    expect(matchSection).toHaveTextContent("88%");
    expect(matchSection).toHaveTextContent("Distributed SQLite");
    expect(matchSection).toHaveTextContent("Rust");
    expect(matchSection).toHaveTextContent("b1, b2");

    const provenanceSection = within(detailPane).getByRole("region", {
      name: "Provenance",
    });
    expect(provenanceSection).toHaveTextContent("Passed");
    expect(provenanceSection).toHaveTextContent("trusted_ats:greenhouse");
    expect(provenanceSection).toHaveTextContent("b4");

    const outcomeSection = within(detailPane).getByRole("region", {
      name: "Submission Outcome",
    });
    expect(outcomeSection).toHaveTextContent("greenhouse");
    expect(outcomeSection).toHaveTextContent("live");
    expect(outcomeSection).toHaveTextContent("Application received!");
    expect(outcomeSection).toHaveTextContent(
      "https://boards.greenhouse.io/helios/confirmation",
    );

    const descriptionSection = within(detailPane).getByRole("region", {
      name: "Job Description",
    });
    expect(descriptionSection).toHaveTextContent(
      "Own core storage and async pipeline runtime.",
    );

    await user.click(historyTab);
    expect(historyTab).toHaveAttribute("aria-selected", "true");
    expect(overviewTab).toHaveAttribute("aria-selected", "false");

    const historyList = within(detailPane).getByRole("list", {
      name: "Audit history",
    });
    const historyItems = within(historyList).getAllByRole("listitem");
    expect(historyItems).toHaveLength(2);
    expect(historyItems[0]).toHaveTextContent("matching");
    expect(historyItems[0]).toHaveTextContent("Pending Tailoring");
    expect(historyItems[0]).toHaveTextContent(
      "Fit score 0.92 passed threshold",
    );
    expect(historyItems[0]).toHaveTextContent("2026-12-15");
    expect(historyItems[1]).toHaveTextContent("submission");
    expect(historyItems[1]).toHaveTextContent("Submitted");
    expect(historyItems[1]).toHaveTextContent("Submitted via Greenhouse adapter");
  });

  it("navigates visible rows with j and k keyboard shortcuts, syncing ?app=<id> and ignoring typing in inputs", async () => {
    const user = userEvent.setup();
    const counts = makeCounts({ awaiting_approval: 2 });
    const items = [
      makeApp({
        application_id: "app-1",
        status: "awaiting_approval",
        listing: { title: "First Role", company: "Alpha" } as ApplicationSummary["listing"],
      }),
      makeApp({
        application_id: "app-2",
        status: "awaiting_approval",
        listing: { title: "Second Role", company: "Beta" } as ApplicationSummary["listing"],
      }),
    ];

    const detailById: Record<string, ApplicationDetail> = {
      "app-1": makeDetail({
        application_id: "app-1",
        status: "awaiting_approval",
        listing: { title: "First Role", company: "Alpha" } as ApplicationDetail["listing"],
      }),
      "app-2": makeDetail({
        application_id: "app-2",
        status: "awaiting_approval",
        listing: { title: "Second Role", company: "Beta" } as ApplicationDetail["listing"],
      }),
    };

    const client: CockpitClient = {
      getQueueStatus: vi.fn().mockResolvedValue({ total: 2, counts }),
      listApplications: vi.fn().mockResolvedValue({
        total: 2,
        limit: 25,
        offset: 0,
        items,
      }),
      getApplication: vi.fn(async (id) => detailById[id]),
      submitApproval: vi.fn(),
      retryApplication: vi.fn(),
      getArtifactText: vi.fn(),
    };

    render(<App client={client} />);
    await screen.findByText("First Role");

    // Typing j/k inside searchbox must NOT trigger row navigation
    const searchInput = screen.getByRole("searchbox", {
      name: /Search applications/i,
    });
    await user.click(searchInput);
    await user.keyboard("jk");
    expect(searchInput).toHaveValue("jk");
    expect(
      screen.queryByRole("complementary", { name: "Application detail" }),
    ).not.toBeInTheDocument();

    // Clear search, blur input, and press j -> opens first row
    await user.clear(searchInput);
    searchInput.blur();
    await user.keyboard("j");
    const detailPane = await screen.findByRole("complementary", {
      name: "Application detail",
    });
    expect(
      await within(detailPane).findByRole("heading", { name: "First Role" }),
    ).toBeInTheDocument();
    expect(window.location.search).toBe("?bucket=needs_review&app=app-1");

    // Press j -> advances to second row
    await user.keyboard("j");
    expect(
      await within(detailPane).findByRole("heading", { name: "Second Role" }),
    ).toBeInTheDocument();
    expect(window.location.search).toBe("?bucket=needs_review&app=app-2");

    // Press k -> returns to first row
    await user.keyboard("k");
    expect(
      await within(detailPane).findByRole("heading", { name: "First Role" }),
    ).toBeInTheDocument();
    expect(window.location.search).toBe("?bucket=needs_review&app=app-1");
  });

  it("supports inline, detail-header, and a/s keyboard Approval Gate triage, updating bucket counts and ignoring inputs", async () => {
    const user = userEvent.setup();

    let statusCounts = makeCounts({
      awaiting_approval: 3,
      pending_submission: 0,
      skipped: 0,
    });
    const allApps: Record<string, ApplicationSummary> = {
      "app-1": makeApp({
        application_id: "app-1",
        status: "awaiting_approval",
        listing: { title: "Role One", company: "Alpha" } as ApplicationSummary["listing"],
      }),
      "app-2": makeApp({
        application_id: "app-2",
        status: "awaiting_approval",
        listing: { title: "Role Two", company: "Beta" } as ApplicationSummary["listing"],
      }),
      "app-3": makeApp({
        application_id: "app-3",
        status: "awaiting_approval",
        listing: { title: "Role Three", company: "Gamma" } as ApplicationSummary["listing"],
      }),
    };
    const allDetails: Record<string, ApplicationDetail> = {
      "app-1": makeDetail({
        application_id: "app-1",
        status: "awaiting_approval",
        listing: { title: "Role One", company: "Alpha" } as ApplicationDetail["listing"],
      }),
      "app-2": makeDetail({
        application_id: "app-2",
        status: "awaiting_approval",
        listing: { title: "Role Two", company: "Beta" } as ApplicationDetail["listing"],
      }),
      "app-3": makeDetail({
        application_id: "app-3",
        status: "awaiting_approval",
        listing: { title: "Role Three", company: "Gamma" } as ApplicationDetail["listing"],
      }),
    };

    const submitApproval = vi.fn<CockpitClient["submitApproval"]>(
      async (id, decision) => {
        const nextStatus =
          decision === "approve" ? "pending_submission" : "skipped";
        allApps[id] = {
          ...allApps[id],
          status: nextStatus,
          approval_decision: decision,
        };
        allDetails[id] = {
          ...allDetails[id],
          status: nextStatus,
          approval_decision: decision,
          audit_history: [
            ...allDetails[id].audit_history,
            {
              stage: null,
              status: nextStatus,
              detail: `Human ${decision}`,
              created_at: "2026-12-15T11:00:00Z",
            },
          ],
        };
        statusCounts = {
          ...statusCounts,
          awaiting_approval: statusCounts.awaiting_approval - 1,
          [nextStatus]: statusCounts[nextStatus] + 1,
        };
        return allApps[id];
      },
    );

    const client: CockpitClient = {
      getQueueStatus: vi.fn(async () => ({
        total: 3,
        counts: { ...statusCounts },
      })),
      listApplications: vi.fn(async (params) => {
        const values = Object.values(allApps).filter((item) =>
          params?.statuses?.length ? params.statuses.includes(item.status) : true,
        );
        return {
          total: values.length,
          limit: 25,
          offset: 0,
          items: values,
        };
      }),
      getApplication: vi.fn(async (id) => allDetails[id]),
      submitApproval,
      retryApplication: vi.fn(),
      getArtifactText: vi.fn(),
    };

    render(<App client={client} />);

    // 1. Inline Approve on Needs Review row app-1
    const list = await screen.findByRole("list", { name: "Applications" });
    const row1 = within(list).getAllByRole("listitem")[0];
    await user.click(within(row1).getByRole("button", { name: "Approve" }));

    expect(submitApproval).toHaveBeenCalledWith("app-1", "approve");
    const bucketsNav = screen.getByRole("navigation", { name: "Queue buckets" });
    expect(
      within(bucketsNav).getByRole("button", { name: /Needs Review/i }),
    ).toHaveTextContent("2");
    expect(
      within(bucketsNav).getByRole("button", { name: /Ready to Submit/i }),
    ).toHaveTextContent("1");
    expect(screen.queryByText("Role One")).not.toBeInTheDocument();

    // 2. Detail header Skip on app-2
    await user.click(screen.getByText("Role Two"));
    const detailPane = await screen.findByRole("complementary", {
      name: "Application detail",
    });
    const detailHeader = detailPane.querySelector(".detail-pane__header");
    expect(detailHeader).not.toBeNull();
    await user.click(
      within(detailPane).getByRole("button", { name: "Skip" }),
    );
    expect(submitApproval).toHaveBeenCalledWith("app-2", "skip");
    expect(
      within(bucketsNav).getByRole("button", { name: /Needs Review/i }),
    ).toHaveTextContent("1");
    expect(
      within(bucketsNav).getByRole("button", { name: /Skipped/i }),
    ).toHaveTextContent("1");
    expect(await within(detailPane).findByText("Skipped")).toBeInTheDocument();
    expect(
      within(detailPane).queryByRole("button", { name: "Approve" }),
    ).not.toBeInTheDocument();

    // 3. Keyboard shortcut `a` / `s` ignored in input, works when focused outside input
    await user.click(screen.getByText("Role Three"));
    expect(
      await within(detailPane).findByRole("heading", { name: "Role Three" }),
    ).toBeInTheDocument();

    const searchInput = screen.getByRole("searchbox", {
      name: /Search applications/i,
    });
    await user.click(searchInput);
    await user.keyboard("as");
    expect(submitApproval).toHaveBeenCalledTimes(2);
    await user.clear(searchInput);
    searchInput.blur();

    await user.keyboard("a");
    expect(submitApproval).toHaveBeenCalledWith("app-3", "approve");
    expect(
      within(bucketsNav).getByRole("button", { name: /Needs Review/i }),
    ).toHaveTextContent("0");
    expect(
      within(bucketsNav).getByRole("button", { name: /Ready to Submit/i }),
    ).toHaveTextContent("2");
  });

  it("displays an error alert when Approval Gate submission fails", async () => {
    const user = userEvent.setup();
    const counts = makeCounts({ awaiting_approval: 1 });
    const items = [
      makeApp({
        application_id: "app-err",
        status: "awaiting_approval",
        listing: { title: "Error Role", company: "Delta" } as ApplicationSummary["listing"],
      }),
    ];

    const client: CockpitClient = {
      getQueueStatus: vi.fn().mockResolvedValue({ total: 1, counts }),
      listApplications: vi.fn().mockResolvedValue({
        total: 1,
        limit: 25,
        offset: 0,
        items,
      }),
      getApplication: vi.fn(),
      submitApproval: vi.fn().mockRejectedValue(new Error("Transition conflict")),
      retryApplication: vi.fn(),
      getArtifactText: vi.fn(),
    };

    render(<App client={client} />);
    const approveBtn = await screen.findByRole("button", { name: "Approve" });
    await user.click(approveBtn);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Transition conflict");
  });

  it("renders Artifacts tab alongside Overview and History, populates switcher strictly from available_artifacts, applies status-aware defaults, and handles empty state", async () => {
    const user = userEvent.setup();
    window.history.replaceState({}, "", "/?bucket=all&app=app-sub");

    const counts = makeCounts({
      submitted: 1,
      awaiting_approval: 1,
      pending_matching: 1,
    });
    const items = [
      makeApp({
        application_id: "app-sub",
        status: "submitted",
        listing: { title: "Submitted Role", company: "Helios" } as ApplicationSummary["listing"],
      }),
      makeApp({
        application_id: "app-rev",
        status: "awaiting_approval",
        listing: { title: "Review Role", company: "Northwind" } as ApplicationSummary["listing"],
      }),
      makeApp({
        application_id: "app-empty",
        status: "pending_matching",
        listing: { title: "Empty Role", company: "Delta" } as ApplicationSummary["listing"],
      }),
    ];

    const detailById: Record<string, ApplicationDetail> = {
      "app-sub": makeDetail({
        application_id: "app-sub",
        status: "submitted",
        available_artifacts: ["resume.pdf", "pre_submit.png", "confirmation.png"],
        listing: { title: "Submitted Role", company: "Helios" } as ApplicationDetail["listing"],
      }),
      "app-rev": makeDetail({
        application_id: "app-rev",
        status: "awaiting_approval",
        available_artifacts: ["resume.pdf", "cover_letter.txt"],
        listing: { title: "Review Role", company: "Northwind" } as ApplicationDetail["listing"],
      }),
      "app-empty": makeDetail({
        application_id: "app-empty",
        status: "pending_matching",
        tailored_package: null,
        available_artifacts: [],
        listing: { title: "Empty Role", company: "Delta" } as ApplicationDetail["listing"],
      }),
    };

    const client: CockpitClient = {
      getQueueStatus: vi.fn().mockResolvedValue({ total: 3, counts }),
      listApplications: vi.fn().mockResolvedValue({
        total: 3,
        limit: 25,
        offset: 0,
        items,
      }),
      getApplication: vi.fn(async (id) => detailById[id]),
      submitApproval: vi.fn(),
      retryApplication: vi.fn(),
      getArtifactText: vi.fn().mockResolvedValue("Cover letter body"),
    };

    render(<App client={client} />);

    const detailPane = await screen.findByRole("complementary", {
      name: "Application detail",
    });

    // Overview, History, Artifacts tabs all present
    expect(within(detailPane).getByRole("tab", { name: "Overview" })).toBeInTheDocument();
    expect(within(detailPane).getByRole("tab", { name: "History" })).toBeInTheDocument();
    const artifactsTab = within(detailPane).getByRole("tab", { name: "Artifacts" });

    // Submitted application defaults to confirmation.png and shows only its available artifacts
    await user.click(artifactsTab);
    expect(artifactsTab).toHaveAttribute("aria-selected", "true");

    const switcher = within(detailPane).getByRole("group", {
      name: "Available artifacts",
    });
    const switcherButtons = within(switcher).getAllByRole("button");
    expect(switcherButtons.map((btn) => btn.textContent)).toEqual([
      "resume.pdf",
      "pre_submit.png",
      "confirmation.png",
    ]);
    expect(
      within(switcher).getByRole("button", { name: "confirmation.png" }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(
      within(switcher).queryByRole("button", { name: "cover_letter.pdf" }),
    ).not.toBeInTheDocument();

    // Non-submitted application defaults to resume.pdf
    await user.click(screen.getByText("Review Role"));
    await user.click(
      await within(detailPane).findByRole("tab", { name: "Artifacts" }),
    );
    const reviewSwitcher = within(detailPane).getByRole("group", {
      name: "Available artifacts",
    });
    expect(
      within(reviewSwitcher).getAllByRole("button").map((btn) => btn.textContent),
    ).toEqual(["resume.pdf", "cover_letter.txt"]);
    expect(
      within(reviewSwitcher).getByRole("button", { name: "resume.pdf" }),
    ).toHaveAttribute("aria-pressed", "true");

    // Empty artifacts state renders cleanly without a switcher
    await user.click(screen.getByText("Empty Role"));
    await user.click(
      await within(detailPane).findByRole("tab", { name: "Artifacts" }),
    );
    expect(
      within(detailPane).queryByRole("group", { name: "Available artifacts" }),
    ).not.toBeInTheDocument();
    expect(
      within(detailPane).getByText(/No artifacts generated/i),
    ).toBeInTheDocument();
  });

  it("renders inline PDF, PNG, cover_letter.txt, and pretty-printed package.json previews with Open raw links and fetch error handling", async () => {
    const user = userEvent.setup();
    window.history.replaceState({}, "", "/?bucket=submitted&app=app-pkg");

    const counts = makeCounts({ submitted: 1 });
    const summary = makeApp({
      application_id: "app-pkg",
      status: "submitted",
      listing: {
        title: "Staff Backend Engineer",
        company: "Helios Labs",
      } as ApplicationSummary["listing"],
    });
    const detail = makeDetail({
      application_id: "app-pkg",
      status: "submitted",
      available_artifacts: [
        "resume.pdf",
        "cover_letter.pdf",
        "cover_letter.txt",
        "package.json",
        "pre_submit.png",
        "confirmation.png",
      ],
      listing: {
        title: "Staff Backend Engineer",
        company: "Helios Labs",
      } as ApplicationDetail["listing"],
    });

    let failPackageJson = true;
    const getArtifactText = vi.fn<CockpitClient["getArtifactText"]>(
      async (_appId, artifactName) => {
        if (artifactName === "cover_letter.txt") {
          return "Dear Helios Team,\n\nI build resilient local-first pipelines.";
        }
        if (artifactName === "package.json") {
          if (failPackageJson) {
            throw new Error("Failed to read package.json");
          }
          return '{"summary":"Grounded profile","kept_bullets":["b1"]}';
        }
        return "";
      },
    );

    const client: CockpitClient = {
      getQueueStatus: vi.fn().mockResolvedValue({ total: 1, counts }),
      listApplications: vi.fn().mockResolvedValue({
        total: 1,
        limit: 25,
        offset: 0,
        items: [summary],
      }),
      getApplication: vi.fn().mockResolvedValue(detail),
      submitApproval: vi.fn(),
      retryApplication: vi.fn(),
      getArtifactText,
    };

    render(<App client={client} />);

    const detailPane = await screen.findByRole("complementary", {
      name: "Application detail",
    });
    await user.click(within(detailPane).getByRole("tab", { name: "Artifacts" }));

    // 1. Submitted defaults to confirmation.png -> inline image + Open raw
    const confirmationImg = within(detailPane).getByRole("img", {
      name: "confirmation.png preview",
    });
    expect(confirmationImg).toHaveAttribute(
      "src",
      "/api/applications/app-pkg/artifacts/confirmation.png",
    );
    expect(
      within(detailPane).getByRole("link", { name: /Open raw/i }),
    ).toHaveAttribute(
      "href",
      "/api/applications/app-pkg/artifacts/confirmation.png",
    );

    // 2. Switch to pre_submit.png -> inline image + Open raw
    await user.click(
      within(detailPane).getByRole("button", { name: "pre_submit.png" }),
    );
    expect(
      within(detailPane).getByRole("img", { name: "pre_submit.png preview" }),
    ).toHaveAttribute(
      "src",
      "/api/applications/app-pkg/artifacts/pre_submit.png",
    );
    expect(
      within(detailPane).getByRole("link", { name: /Open raw/i }),
    ).toHaveAttribute(
      "href",
      "/api/applications/app-pkg/artifacts/pre_submit.png",
    );

    // 3. Switch to resume.pdf and cover_letter.pdf -> inline PDF iframe + Open raw
    await user.click(
      within(detailPane).getByRole("button", { name: "resume.pdf" }),
    );
    const resumeFrame = within(detailPane).getByTitle("resume.pdf preview");
    expect(resumeFrame.tagName).toBe("IFRAME");
    expect(resumeFrame).toHaveAttribute(
      "src",
      "/api/applications/app-pkg/artifacts/resume.pdf",
    );
    const resumeRawLink = within(detailPane).getByRole("link", {
      name: /Open raw/i,
    });
    expect(resumeRawLink).toHaveAttribute(
      "href",
      "/api/applications/app-pkg/artifacts/resume.pdf",
    );
    expect(resumeRawLink).toHaveAttribute("target", "_blank");

    await user.click(
      within(detailPane).getByRole("button", { name: "cover_letter.pdf" }),
    );
    const coverFrame = within(detailPane).getByTitle("cover_letter.pdf preview");
    expect(coverFrame.tagName).toBe("IFRAME");
    expect(coverFrame).toHaveAttribute(
      "src",
      "/api/applications/app-pkg/artifacts/cover_letter.pdf",
    );
    expect(
      within(detailPane).getByRole("link", { name: /Open raw/i }),
    ).toHaveAttribute(
      "href",
      "/api/applications/app-pkg/artifacts/cover_letter.pdf",
    );

    // 4. Switch to cover_letter.txt -> fetches text and displays formatted text + Open raw
    await user.click(
      within(detailPane).getByRole("button", { name: "cover_letter.txt" }),
    );
    expect(getArtifactText).toHaveBeenCalledWith(
      "app-pkg",
      "cover_letter.txt",
      expect.any(AbortSignal),
    );
    expect(
      await within(detailPane).findByText(
        /I build resilient local-first pipelines\./,
      ),
    ).toBeInTheDocument();
    expect(
      within(detailPane).getByRole("link", { name: /Open raw/i }),
    ).toHaveAttribute(
      "href",
      "/api/applications/app-pkg/artifacts/cover_letter.txt",
    );

    // 5. Switch to package.json -> handles fetch error gracefully, then pretty-prints valid JSON
    await user.click(
      within(detailPane).getByRole("button", { name: "package.json" }),
    );
    expect(
      await within(detailPane).findByRole("alert"),
    ).toHaveTextContent("Failed to read package.json");
    expect(
      within(detailPane).getByRole("link", { name: /Open raw/i }),
    ).toHaveAttribute(
      "href",
      "/api/applications/app-pkg/artifacts/package.json",
    );

    failPackageJson = false;
    await user.click(
      within(detailPane).getByRole("button", { name: "cover_letter.txt" }),
    );
    await user.click(
      within(detailPane).getByRole("button", { name: "package.json" }),
    );
    const jsonBlock = await within(detailPane).findByTestId("artifact-text-content");
    expect(jsonBlock.textContent).toContain('  "summary": "Grounded profile"');
    expect(jsonBlock.textContent).toContain('  "kept_bullets": [');
  });

  it("surfaces provenance failure and fallback warnings alongside the artifact viewer only when present", async () => {
    const user = userEvent.setup();
    window.history.replaceState({}, "", "/?bucket=all&app=app-warn");

    const counts = makeCounts({ awaiting_approval: 2 });
    const items = [
      makeApp({
        application_id: "app-warn",
        status: "awaiting_approval",
        provenance_passed: false,
        used_fallback: true,
        listing: { title: "Flagged Role", company: "Acme Corp" } as ApplicationSummary["listing"],
      }),
      makeApp({
        application_id: "app-clean",
        status: "awaiting_approval",
        provenance_passed: true,
        used_fallback: false,
        listing: { title: "Clean Role", company: "Northwind" } as ApplicationSummary["listing"],
      }),
    ];

    const detailById: Record<string, ApplicationDetail> = {
      "app-warn": makeDetail({
        application_id: "app-warn",
        status: "awaiting_approval",
        available_artifacts: ["resume.pdf", "cover_letter.pdf"],
        tailored_package: {
          resume_pdf_url: "/api/applications/app-warn/artifacts/resume.pdf",
          cover_letter_pdf_url: "/api/applications/app-warn/artifacts/cover_letter.pdf",
          cover_letter_txt_url: "/api/applications/app-warn/artifacts/cover_letter.txt",
          package_json_url: "/api/applications/app-warn/artifacts/package.json",
          provenance_report: {
            passed: false,
            violations: ["Invented metric 40% in b1"],
            fallback_bullet_ids: ["b1"],
            retries: 1,
            used_fallback: true,
          },
          kept_bullet_ids: ["b1"],
          trimmed_bullet_ids: [],
          auto_approved: false,
          auto_approved_reason: null,
        },
        listing: { title: "Flagged Role", company: "Acme Corp" } as ApplicationDetail["listing"],
      }),
      "app-clean": makeDetail({
        application_id: "app-clean",
        status: "awaiting_approval",
        available_artifacts: ["resume.pdf"],
        listing: { title: "Clean Role", company: "Northwind" } as ApplicationDetail["listing"],
      }),
    };

    const client: CockpitClient = {
      getQueueStatus: vi.fn().mockResolvedValue({ total: 2, counts }),
      listApplications: vi.fn().mockResolvedValue({
        total: 2,
        limit: 25,
        offset: 0,
        items,
      }),
      getApplication: vi.fn(async (id) => detailById[id]),
      submitApproval: vi.fn(),
      retryApplication: vi.fn(),
      getArtifactText: vi.fn(),
    };

    render(<App client={client} />);

    const detailPane = await screen.findByRole("complementary", {
      name: "Application detail",
    });
    await user.click(within(detailPane).getByRole("tab", { name: "Artifacts" }));

    const warningsRegion = within(detailPane).getByRole("region", {
      name: "Provenance warnings",
    });
    expect(warningsRegion).toHaveTextContent("Provenance check failed");
    expect(warningsRegion).toHaveTextContent("Invented metric 40% in b1");
    expect(warningsRegion).toHaveTextContent("Canonical fallback applied");
    expect(warningsRegion).toHaveTextContent("Fallback bullets: b1");
    expect(within(detailPane).getByTitle("resume.pdf preview")).toBeInTheDocument();

    // Clean application renders no provenance warning banner
    await user.click(screen.getByText("Clean Role"));
    await user.click(
      await within(detailPane).findByRole("tab", { name: "Artifacts" }),
    );
    expect(
      within(detailPane).queryByRole("region", { name: "Provenance warnings" }),
    ).not.toBeInTheDocument();
  });

  it("exposes inline Retry only on failed rows and recovery form only for failed or submission statuses", async () => {
    const user = userEvent.setup();
    window.history.replaceState({}, "", "/?bucket=all");

    const counts = makeCounts({
      awaiting_approval: 1,
      pending_submission: 1,
      submission: 1,
      failed: 1,
      submitted: 1,
    });
    const items = [
      makeApp({
        application_id: "app-rev",
        status: "awaiting_approval",
        listing: { title: "Review Role", company: "Alpha" } as ApplicationSummary["listing"],
      }),
      makeApp({
        application_id: "app-ready",
        status: "pending_submission",
        listing: { title: "Ready Role", company: "Beta" } as ApplicationSummary["listing"],
      }),
      makeApp({
        application_id: "app-sub-stale",
        status: "submission",
        listing: { title: "Stale Submit Role", company: "Gamma" } as ApplicationSummary["listing"],
      }),
      makeApp({
        application_id: "app-fail",
        status: "failed",
        error: "Playwright timeout",
        listing: { title: "Failed Role", company: "Delta" } as ApplicationSummary["listing"],
      }),
      makeApp({
        application_id: "app-done",
        status: "submitted",
        listing: { title: "Submitted Role", company: "Epsilon" } as ApplicationSummary["listing"],
      }),
    ];
    const detailById: Record<string, ApplicationDetail> = {
      "app-rev": makeDetail({
        application_id: "app-rev",
        status: "awaiting_approval",
        listing: { title: "Review Role", company: "Alpha" } as ApplicationDetail["listing"],
      }),
      "app-ready": makeDetail({
        application_id: "app-ready",
        status: "pending_submission",
        listing: { title: "Ready Role", company: "Beta" } as ApplicationDetail["listing"],
      }),
      "app-sub-stale": makeDetail({
        application_id: "app-sub-stale",
        status: "submission",
        listing: { title: "Stale Submit Role", company: "Gamma" } as ApplicationDetail["listing"],
      }),
      "app-fail": makeDetail({
        application_id: "app-fail",
        status: "failed",
        error: "Playwright timeout",
        listing: { title: "Failed Role", company: "Delta" } as ApplicationDetail["listing"],
      }),
      "app-done": makeDetail({
        application_id: "app-done",
        status: "submitted",
        listing: { title: "Submitted Role", company: "Epsilon" } as ApplicationDetail["listing"],
      }),
    };

    const client: CockpitClient = {
      getQueueStatus: vi.fn().mockResolvedValue({ total: 5, counts }),
      listApplications: vi.fn().mockResolvedValue({
        total: 5,
        limit: 25,
        offset: 0,
        items,
      }),
      getApplication: vi.fn(async (id) => detailById[id]),
      submitApproval: vi.fn(),
      retryApplication: vi.fn(),
      getArtifactText: vi.fn(),
    };

    render(<App client={client} />);
    await screen.findByText("Failed Role");

    // Inline Retry button is rendered ONLY on the failed row
    const retryButtons = screen.getAllByRole("button", { name: "Retry" });
    expect(retryButtons).toHaveLength(1);
    const failedRow = screen.getByText("Failed Role").closest("li");
    expect(failedRow).not.toBeNull();
    expect(
      within(failedRow as HTMLElement).getByRole("button", { name: "Retry" }),
    ).toBeInTheDocument();

    // Non-eligible rows do NOT expose recovery form when opened
    await user.click(screen.getByText("Submitted Role"));
    const detailPane = await screen.findByRole("complementary", {
      name: "Application detail",
    });
    expect(
      await within(detailPane).findByRole("heading", { name: "Submitted Role" }),
    ).toBeInTheDocument();
    expect(
      within(detailPane).queryByRole("region", { name: "Manual recovery" }),
    ).not.toBeInTheDocument();

    await user.click(screen.getByText("Ready Role"));
    expect(
      await within(detailPane).findByRole("heading", { name: "Ready Role" }),
    ).toBeInTheDocument();
    expect(
      within(detailPane).queryByRole("region", { name: "Manual recovery" }),
    ).not.toBeInTheDocument();

    // Clicking inline Retry on the Failed row opens detail pane & focuses target stage selector
    await user.click(
      within(failedRow as HTMLElement).getByRole("button", { name: "Retry" }),
    );
    expect(
      await within(detailPane).findByRole("heading", { name: "Failed Role" }),
    ).toBeInTheDocument();
    const recoveryRegion = within(detailPane).getByRole("region", {
      name: "Manual recovery",
    });
    const targetSelect = within(recoveryRegion).getByRole("combobox", {
      name: /Target stage/i,
    });
    expect(targetSelect).toHaveFocus();
    expect(
      within(recoveryRegion).queryByRole("checkbox"),
    ).not.toBeInTheDocument();

    // Stale submission row also exposes recovery form in detail pane
    await user.click(screen.getByText("Stale Submit Role"));
    expect(
      await within(detailPane).findByRole("heading", { name: "Stale Submit Role" }),
    ).toBeInTheDocument();
    expect(
      within(detailPane).getByRole("region", { name: "Manual recovery" }),
    ).toBeInTheDocument();
  });

  it("retries a failed application with target stage and optional detail note, refreshing counts, list, and audit history", async () => {
    const user = userEvent.setup();
    window.history.replaceState({}, "", "/?bucket=failed");

    let statusCounts = makeCounts({ failed: 1 });
    const apps: Record<string, ApplicationSummary> = {
      "app-fail": makeApp({
        application_id: "app-fail",
        status: "failed",
        error: "PDF rendering crashed",
        listing: { title: "Failed Tailor Role", company: "Northwind" } as ApplicationSummary["listing"],
      }),
    };
    const details: Record<string, ApplicationDetail> = {
      "app-fail": makeDetail({
        application_id: "app-fail",
        status: "failed",
        error: "PDF rendering crashed",
        audit_history: [
          {
            stage: "tailoring",
            status: "failed",
            detail: "PDF rendering crashed",
            created_at: "2026-12-15T10:05:00Z",
          },
        ],
        listing: { title: "Failed Tailor Role", company: "Northwind" } as ApplicationDetail["listing"],
      }),
    };

    const retryApplication = vi.fn<CockpitClient["retryApplication"]>(
      async (id, payload) => {
        apps[id] = {
          ...apps[id],
          status: payload.target_status,
          claimed_by: null,
          error: null,
        };
        details[id] = {
          ...details[id],
          status: payload.target_status,
          claimed_by: null,
          error: null,
          audit_history: [
            ...details[id].audit_history,
            {
              stage: null,
              status: payload.target_status,
              detail: payload.detail ?? "Manual retry via Pipeline Cockpit",
              created_at: "2026-12-15T11:15:00Z",
            },
          ],
        };
        statusCounts = {
          ...statusCounts,
          failed: 0,
          [payload.target_status]: statusCounts[payload.target_status] + 1,
        };
        return apps[id];
      },
    );

    const client: CockpitClient = {
      getQueueStatus: vi.fn(async () => ({
        total: 1,
        counts: { ...statusCounts },
      })),
      listApplications: vi.fn(async (params) => {
        const values = Object.values(apps).filter((item) =>
          params?.statuses?.length ? params.statuses.includes(item.status) : true,
        );
        return {
          total: values.length,
          limit: 25,
          offset: 0,
          items: values,
        };
      }),
      getApplication: vi.fn(async (id) => details[id]),
      submitApproval: vi.fn(),
      retryApplication,
      getArtifactText: vi.fn(),
    };

    render(<App client={client} />);

    const list = await screen.findByRole("list", { name: "Applications" });
    await user.click(within(list).getByRole("button", { name: "Retry" }));

    const detailPane = await screen.findByRole("complementary", {
      name: "Application detail",
    });
    expect(
      within(detailPane).getByRole("status", { name: "Failure details" }),
    ).toHaveTextContent("PDF rendering crashed");

    const recoveryRegion = within(detailPane).getByRole("region", {
      name: "Manual recovery",
    });
    await user.selectOptions(
      within(recoveryRegion).getByRole("combobox", { name: /Target stage/i }),
      "pending_tailoring",
    );
    await user.type(
      within(recoveryRegion).getByRole("textbox", { name: /Detail note/i }),
      "Retrying after Chromium restart",
    );
    await user.click(
      within(recoveryRegion).getByRole("button", { name: "Retry" }),
    );

    expect(retryApplication).toHaveBeenCalledWith("app-fail", {
      target_status: "pending_tailoring",
      detail: "Retrying after Chromium restart",
    });

    const bucketsNav = screen.getByRole("navigation", { name: "Queue buckets" });
    expect(
      within(bucketsNav).getByRole("button", { name: /Failed/i }),
    ).toHaveTextContent("0");
    expect(
      within(bucketsNav).getByRole("button", { name: /In Progress/i }),
    ).toHaveTextContent("1");

    expect(
      within(detailPane).getByText("Pending Tailoring"),
    ).toBeInTheDocument();
    expect(
      within(detailPane).queryByRole("status", { name: "Failure details" }),
    ).not.toBeInTheDocument();
    expect(
      within(detailPane).queryByRole("region", { name: "Manual recovery" }),
    ).not.toBeInTheDocument();

    await user.click(within(detailPane).getByRole("tab", { name: "History" }));
    const historyList = within(detailPane).getByRole("list", {
      name: "Audit history",
    });
    expect(historyList).toHaveTextContent("Retrying after Chromium restart");
    expect(historyList).toHaveTextContent("Pending Tailoring");
  });

  it("requires explicit ADR-0005 double-submission confirmation before retrying a submission record", async () => {
    const user = userEvent.setup();
    window.history.replaceState({}, "", "/?bucket=in_progress&app=app-stale");

    let statusCounts = makeCounts({ submission: 1 });
    const apps: Record<string, ApplicationSummary> = {
      "app-stale": makeApp({
        application_id: "app-stale",
        status: "submission",
        claimed_by: "submit-worker-1",
        listing: { title: "Stale Submission Role", company: "Helios" } as ApplicationSummary["listing"],
      }),
    };
    const details: Record<string, ApplicationDetail> = {
      "app-stale": makeDetail({
        application_id: "app-stale",
        status: "submission",
        claimed_by: "submit-worker-1",
        audit_history: [
          {
            stage: "submission",
            status: "submission",
            detail: "submit-worker-1",
            created_at: "2026-12-15T10:10:00Z",
          },
        ],
        listing: { title: "Stale Submission Role", company: "Helios" } as ApplicationDetail["listing"],
      }),
    };

    const retryApplication = vi.fn<CockpitClient["retryApplication"]>(
      async (id, payload) => {
        apps[id] = {
          ...apps[id],
          status: payload.target_status,
          claimed_by: null,
          error: null,
        };
        details[id] = {
          ...details[id],
          status: payload.target_status,
          claimed_by: null,
          error: null,
          audit_history: [
            ...details[id].audit_history,
            {
              stage: null,
              status: payload.target_status,
              detail: payload.detail ?? "Manual retry via Pipeline Cockpit",
              created_at: "2026-12-15T11:20:00Z",
            },
          ],
        };
        statusCounts = {
          ...statusCounts,
          submission: 0,
          [payload.target_status]: statusCounts[payload.target_status] + 1,
        };
        return apps[id];
      },
    );

    const client: CockpitClient = {
      getQueueStatus: vi.fn(async () => ({
        total: 1,
        counts: { ...statusCounts },
      })),
      listApplications: vi.fn(async (params) => {
        const values = Object.values(apps).filter((item) =>
          params?.statuses?.length ? params.statuses.includes(item.status) : true,
        );
        return {
          total: values.length,
          limit: 25,
          offset: 0,
          items: values,
        };
      }),
      getApplication: vi.fn(async (id) => details[id]),
      submitApproval: vi.fn(),
      retryApplication,
      getArtifactText: vi.fn(),
    };

    render(<App client={client} />);

    const detailPane = await screen.findByRole("complementary", {
      name: "Application detail",
    });
    const recoveryRegion = await within(detailPane).findByRole("region", {
      name: "Manual recovery",
    });

    expect(
      within(recoveryRegion).getByRole("combobox", { name: /Target stage/i }),
    ).toHaveValue("pending_submission");

    const confirmCheckbox = within(recoveryRegion).getByRole("checkbox", {
      name: /double-submission|confirm/i,
    });
    expect(confirmCheckbox).not.toBeChecked();

    const submitButton = within(recoveryRegion).getByRole("button", {
      name: "Retry",
    });
    expect(submitButton).toBeDisabled();

    await user.click(confirmCheckbox);
    expect(confirmCheckbox).toBeChecked();
    expect(submitButton).toBeEnabled();

    await user.click(submitButton);

    expect(retryApplication).toHaveBeenCalledWith("app-stale", {
      target_status: "pending_submission",
      confirm_submission_requeue: true,
    });

    const bucketsNav = screen.getByRole("navigation", { name: "Queue buckets" });
    expect(
      within(bucketsNav).getByRole("button", { name: /In Progress/i }),
    ).toHaveTextContent("0");
    expect(
      within(bucketsNav).getByRole("button", { name: /Ready to Submit/i }),
    ).toHaveTextContent("1");
    expect(
      within(detailPane).getByText("Pending Submission"),
    ).toBeInTheDocument();

    await user.click(within(detailPane).getByRole("tab", { name: "History" }));
    expect(
      within(detailPane).getByRole("list", { name: "Audit history" }),
    ).toHaveTextContent("Manual retry via Pipeline Cockpit");
  });

  it("displays API conflict or validation errors in the recovery form, preserves form state, and clears on successful retry", async () => {
    const user = userEvent.setup();
    window.history.replaceState({}, "", "/?bucket=failed&app=app-fail");

    let statusCounts = makeCounts({ failed: 1 });
    const summary = makeApp({
      application_id: "app-fail",
      status: "failed",
      error: "Selector mismatch",
      listing: { title: "Conflict Role", company: "Northwind" } as ApplicationSummary["listing"],
    });
    const detail = makeDetail({
      application_id: "app-fail",
      status: "failed",
      error: "Selector mismatch",
      listing: { title: "Conflict Role", company: "Northwind" } as ApplicationDetail["listing"],
    });

    const retryApplication = vi
      .fn<CockpitClient["retryApplication"]>()
      .mockRejectedValueOnce(
        new CockpitApiError(
          409,
          "invalid_transition",
          "Cannot requeue without fresh verification.",
        ),
      )
      .mockImplementationOnce(async (_id, payload) => {
        statusCounts = makeCounts({ [payload.target_status]: 1 });
        return {
          ...summary,
          status: payload.target_status,
          error: null,
        };
      });

    const client: CockpitClient = {
      getQueueStatus: vi.fn(async () => ({
        total: 1,
        counts: { ...statusCounts },
      })),
      listApplications: vi.fn().mockResolvedValue({
        total: 1,
        limit: 25,
        offset: 0,
        items: [summary],
      }),
      getApplication: vi.fn().mockResolvedValue(detail),
      submitApproval: vi.fn(),
      retryApplication,
      getArtifactText: vi.fn(),
    };

    render(<App client={client} />);

    const detailPane = await screen.findByRole("complementary", {
      name: "Application detail",
    });
    const recoveryRegion = await within(detailPane).findByRole("region", {
      name: "Manual recovery",
    });

    const targetSelect = within(recoveryRegion).getByRole("combobox", {
      name: /Target stage/i,
    });
    const detailInput = within(recoveryRegion).getByRole("textbox", {
      name: /Detail note/i,
    });
    await user.selectOptions(targetSelect, "pending_tailoring");
    await user.type(detailInput, "Check selector fix");
    await user.click(
      within(recoveryRegion).getByRole("button", { name: "Retry" }),
    );

    const alert = await within(recoveryRegion).findByRole("alert");
    expect(alert).toHaveTextContent(
      "Cannot requeue without fresh verification.",
    );
    expect(targetSelect).toHaveValue("pending_tailoring");
    expect(detailInput).toHaveValue("Check selector fix");

    await user.click(
      within(recoveryRegion).getByRole("button", { name: "Retry" }),
    );

    expect(retryApplication).toHaveBeenCalledTimes(2);
    expect(
      within(detailPane).queryByRole("alert"),
    ).not.toBeInTheDocument();
  });
});
