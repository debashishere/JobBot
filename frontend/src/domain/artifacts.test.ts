import { describe, expect, it } from "vitest";
import type { TailoredPackageDetail } from "../api/types";
import {
  buildArtifactUrl,
  filterAvailableArtifacts,
  formatArtifactTextContent,
  getProvenanceWarnings,
  resolveDefaultArtifact,
} from "./artifacts";

describe("filterAvailableArtifacts", () => {
  it("filters to supported artifacts in canonical display order", () => {
    const result = filterAvailableArtifacts([
      "confirmation.png",
      "unknown.bin",
      "package.json",
      "resume.pdf",
      "pre_submit.png",
      "resume.pdf",
    ]);

    expect(result.map((entry) => entry.name)).toEqual([
      "resume.pdf",
      "package.json",
      "pre_submit.png",
      "confirmation.png",
    ]);
    expect(result.map((entry) => entry.kind)).toEqual([
      "pdf",
      "json",
      "image",
      "image",
    ]);
  });
});

describe("resolveDefaultArtifact", () => {
  it("selects confirmation.png first when submitted and available", () => {
    expect(
      resolveDefaultArtifact(
        ["resume.pdf", "cover_letter.pdf", "confirmation.png"],
        "submitted",
      ),
    ).toBe("confirmation.png");
  });

  it("falls back to resume.pdf when submitted without confirmation.png", () => {
    expect(
      resolveDefaultArtifact(["cover_letter.txt", "resume.pdf"], "submitted"),
    ).toBe("resume.pdf");
  });

  it("selects resume.pdf for non-submitted applications when present", () => {
    expect(
      resolveDefaultArtifact(
        ["cover_letter.pdf", "resume.pdf", "confirmation.png"],
        "awaiting_approval",
      ),
    ).toBe("resume.pdf");
  });

  it("falls back to the first available artifact in switcher order when resume.pdf is absent, or null when empty", () => {
    expect(
      resolveDefaultArtifact(["pre_submit.png", "package.json"], "failed"),
    ).toBe("package.json");
    expect(
      resolveDefaultArtifact(["pre_submit.png", "confirmation.png"], "failed"),
    ).toBe("pre_submit.png");
    expect(resolveDefaultArtifact([], "awaiting_approval")).toBeNull();
    expect(resolveDefaultArtifact(["unsupported.log"], "awaiting_approval")).toBeNull();
  });
});

describe("buildArtifactUrl", () => {
  it("encodes applicationId and artifactName into the API artifact route", () => {
    expect(buildArtifactUrl("app/42", "resume.pdf")).toBe(
      "/api/applications/app%2F42/artifacts/resume.pdf",
    );
  });
});

describe("formatArtifactTextContent", () => {
  it("pretty-prints valid package.json and falls back gracefully on malformed JSON", () => {
    expect(
      formatArtifactTextContent("package.json", '{"summary":"Hello","bullets":["b1"]}'),
    ).toEqual({
      formattedText: '{\n  "summary": "Hello",\n  "bullets": [\n    "b1"\n  ]\n}',
      parseError: null,
    });

    const malformed = formatArtifactTextContent("package.json", "{not-json");
    expect(malformed.formattedText).toBe("{not-json");
    expect(malformed.parseError).toMatch(/invalid json/i);
  });

  it("returns cover_letter.txt verbatim without parse warnings", () => {
    const raw = "Dear Hiring Manager,\n\nExcited to apply.\n";
    expect(formatArtifactTextContent("cover_letter.txt", raw)).toEqual({
      formattedText: raw,
      parseError: null,
    });
  });
});

describe("getProvenanceWarnings", () => {
  function makeTailoredPackage(
    overrides: Partial<TailoredPackageDetail["provenance_report"]> = {},
  ): TailoredPackageDetail {
    return {
      resume_pdf_url: "/api/applications/app-1/artifacts/resume.pdf",
      cover_letter_pdf_url: "/api/applications/app-1/artifacts/cover_letter.pdf",
      cover_letter_txt_url: "/api/applications/app-1/artifacts/cover_letter.txt",
      package_json_url: "/api/applications/app-1/artifacts/package.json",
      provenance_report: {
        passed: true,
        violations: [],
        fallback_bullet_ids: [],
        retries: 0,
        used_fallback: false,
        ...overrides,
      },
      kept_bullet_ids: ["b1"],
      trimmed_bullet_ids: [],
      auto_approved: false,
      auto_approved_reason: null,
    };
  }

  it("returns no warnings when provenance passed cleanly without fallback", () => {
    expect(getProvenanceWarnings(null)).toEqual([]);
    expect(getProvenanceWarnings(makeTailoredPackage())).toEqual([]);
  });

  it("returns failure and fallback warnings with violations and fallback bullet IDs", () => {
    const warnings = getProvenanceWarnings(
      makeTailoredPackage({
        passed: false,
        used_fallback: true,
        retries: 1,
        fallback_bullet_ids: ["b2", "b3"],
        violations: ["Unverified metric 99% in b2"],
      }),
    );

    expect(warnings).toHaveLength(2);
    expect(warnings[0]).toMatchObject({
      severity: "error",
      title: "Provenance check failed",
    });
    expect(warnings[0].details).toContain("Unverified metric 99% in b2");
    expect(warnings[1]).toMatchObject({
      severity: "warning",
      title: "Canonical fallback applied",
    });
    expect(warnings[1].details[0]).toContain("b2, b3");
  });
});
