import type { ApplicationStatus, TailoredPackageDetail } from "../api/types";

export const ARTIFACT_CATALOG = [
  { name: "resume.pdf", label: "resume.pdf", kind: "pdf" },
  { name: "cover_letter.pdf", label: "cover_letter.pdf", kind: "pdf" },
  { name: "cover_letter.txt", label: "cover_letter.txt", kind: "text" },
  { name: "package.json", label: "package.json", kind: "json" },
  { name: "pre_submit.png", label: "pre_submit.png", kind: "image" },
  { name: "confirmation.png", label: "confirmation.png", kind: "image" },
] as const;

export type ArtifactName = (typeof ARTIFACT_CATALOG)[number]["name"];
export type ArtifactKind = (typeof ARTIFACT_CATALOG)[number]["kind"];

export interface ArtifactDescriptor {
  readonly name: ArtifactName;
  readonly label: string;
  readonly kind: ArtifactKind;
}

const ARTIFACT_BY_NAME = new Map<string, ArtifactDescriptor>(
  ARTIFACT_CATALOG.map((item) => [item.name, item]),
);

export function isArtifactName(value: string): value is ArtifactName {
  return ARTIFACT_BY_NAME.has(value);
}

export function getArtifactDescriptor(
  name: ArtifactName,
): ArtifactDescriptor {
  return ARTIFACT_BY_NAME.get(name)!;
}

export function filterAvailableArtifacts(
  availableArtifacts: readonly string[],
): ArtifactDescriptor[] {
  const present = new Set(availableArtifacts);
  return ARTIFACT_CATALOG.filter((item) => present.has(item.name));
}

export function resolveDefaultArtifact(
  availableArtifacts: readonly string[],
  status: ApplicationStatus,
): ArtifactName | null {
  const available = filterAvailableArtifacts(availableArtifacts);
  if (available.length === 0) {
    return null;
  }
  const availableNames = new Set(available.map((item) => item.name));
  if (status === "submitted" && availableNames.has("confirmation.png")) {
    return "confirmation.png";
  }
  if (availableNames.has("resume.pdf")) {
    return "resume.pdf";
  }
  return available[0].name;
}

export function buildArtifactUrl(
  applicationId: string,
  artifactName: ArtifactName,
): string {
  return `/api/applications/${encodeURIComponent(applicationId)}/artifacts/${encodeURIComponent(artifactName)}`;
}

export interface FormattedArtifactText {
  readonly formattedText: string;
  readonly parseError: string | null;
}

export function formatArtifactTextContent(
  artifactName: ArtifactName,
  rawText: string,
): FormattedArtifactText {
  if (artifactName !== "package.json") {
    return { formattedText: rawText, parseError: null };
  }
  try {
    const parsed: unknown = JSON.parse(rawText);
    return {
      formattedText: JSON.stringify(parsed, null, 2),
      parseError: null,
    };
  } catch (err) {
    return {
      formattedText: rawText,
      parseError:
        err instanceof Error
          ? `Invalid JSON (${err.message}); showing raw text.`
          : "Invalid JSON; showing raw text.",
    };
  }
}

export interface ProvenanceWarning {
  readonly id: string;
  readonly severity: "error" | "warning";
  readonly title: string;
  readonly details: readonly string[];
}

export function getProvenanceWarnings(
  tailoredPackage: TailoredPackageDetail | null,
): ProvenanceWarning[] {
  if (!tailoredPackage) {
    return [];
  }
  const report = tailoredPackage.provenance_report;
  const warnings: ProvenanceWarning[] = [];

  if (!report.passed || report.violations.length > 0) {
    warnings.push({
      id: "provenance-failed",
      severity: "error",
      title: "Provenance check failed",
      details:
        report.violations.length > 0
          ? report.violations
          : ["Tailored output did not pass deterministic provenance validation."],
    });
  }

  if (report.used_fallback) {
    const details: string[] = [];
    if (report.fallback_bullet_ids.length > 0) {
      details.push(
        `Fallback bullets: ${report.fallback_bullet_ids.join(", ")}`,
      );
    } else {
      details.push(
        "Canonical Master Profile text was substituted for unverified tailored output.",
      );
    }
    if (report.retries > 0) {
      details.push(`Retries attempted: ${report.retries}`);
    }
    warnings.push({
      id: "provenance-fallback",
      severity: "warning",
      title: "Canonical fallback applied",
      details,
    });
  }

  return warnings;
}
