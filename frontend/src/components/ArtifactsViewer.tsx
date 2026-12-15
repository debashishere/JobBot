import { useEffect, useMemo, useState } from "react";
import type { ApplicationDetail } from "../api/types";
import {
  buildArtifactUrl,
  filterAvailableArtifacts,
  formatArtifactTextContent,
  getArtifactDescriptor,
  getProvenanceWarnings,
  resolveDefaultArtifact,
  type ArtifactName,
} from "../domain/artifacts";

export type ArtifactTextFetcher = (
  applicationId: string,
  artifactName: ArtifactName,
  signal?: AbortSignal,
) => Promise<string>;

export interface ArtifactsViewerProps {
  detail: ApplicationDetail;
  fetchArtifactText: ArtifactTextFetcher;
}

export function ArtifactsViewer({
  detail,
  fetchArtifactText,
}: ArtifactsViewerProps) {
  const availableArtifacts = useMemo(
    () => filterAvailableArtifacts(detail.available_artifacts),
    [detail.available_artifacts],
  );
  const defaultArtifact = useMemo(
    () => resolveDefaultArtifact(detail.available_artifacts, detail.status),
    [detail.available_artifacts, detail.status],
  );

  const [selectedArtifact, setSelectedArtifact] = useState<ArtifactName | null>(
    defaultArtifact,
  );
  const [textContent, setTextContent] = useState<string | null>(null);
  const [textLoading, setTextLoading] = useState<boolean>(false);
  const [textError, setTextError] = useState<string | null>(null);
  const [imageError, setImageError] = useState<boolean>(false);

  useEffect(() => {
    setSelectedArtifact(defaultArtifact);
  }, [detail.application_id, defaultArtifact]);

  const activeArtifact = useMemo(() => {
    if (
      selectedArtifact &&
      availableArtifacts.some((item) => item.name === selectedArtifact)
    ) {
      return selectedArtifact;
    }
    return defaultArtifact;
  }, [selectedArtifact, availableArtifacts, defaultArtifact]);

  const activeDescriptor = activeArtifact
    ? getArtifactDescriptor(activeArtifact)
    : null;
  const activeUrl = activeArtifact
    ? buildArtifactUrl(detail.application_id, activeArtifact)
    : null;

  useEffect(() => {
    setImageError(false);
    setTextContent(null);
    setTextError(null);

    if (
      !activeDescriptor ||
      (activeDescriptor.kind !== "text" && activeDescriptor.kind !== "json")
    ) {
      setTextLoading(false);
      return;
    }

    const artifactToLoad = activeDescriptor.name;
    const controller = new AbortController();
    let cancelled = false;

    async function loadTextArtifact() {
      setTextLoading(true);
      try {
        const content = await fetchArtifactText(
          detail.application_id,
          artifactToLoad,
          controller.signal,
        );
        if (!cancelled) {
          setTextContent(content);
        }
      } catch (err) {
        if (cancelled || controller.signal.aborted) {
          return;
        }
        setTextError(
          err instanceof Error
            ? err.message
            : `Failed to load ${artifactToLoad}.`,
        );
      } finally {
        if (!cancelled) {
          setTextLoading(false);
        }
      }
    }

    void loadTextArtifact();
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [detail.application_id, activeDescriptor, fetchArtifactText]);

  const formattedText = useMemo(() => {
    if (!activeDescriptor || textContent === null) {
      return null;
    }
    return formatArtifactTextContent(activeDescriptor.name, textContent);
  }, [activeDescriptor, textContent]);

  const provenanceWarnings = useMemo(
    () => getProvenanceWarnings(detail.tailored_package),
    [detail.tailored_package],
  );

  const warningsSection =
    provenanceWarnings.length > 0 ? (
      <section
        className="artifact-provenance-warnings"
        aria-label="Provenance warnings"
      >
        {provenanceWarnings.map((warning) => (
          <div
            key={warning.id}
            className={`artifact-provenance-warning artifact-provenance-warning--${warning.severity}`}
            role="status"
          >
            <strong className="artifact-provenance-warning__title">
              {warning.title}
            </strong>
            <ul className="artifact-provenance-warning__list">
              {warning.details.map((item, idx) => (
                <li key={`${warning.id}-${idx}`}>{item}</li>
              ))}
            </ul>
          </div>
        ))}
      </section>
    ) : null;

  if (availableArtifacts.length === 0 || !activeDescriptor || !activeUrl) {
    return (
      <div className="artifacts-viewer">
        {warningsSection}
        <section className="detail-section" aria-label="Artifacts">
          <p className="detail-section__empty">
            No artifacts generated for this application yet.
          </p>
        </section>
      </div>
    );
  }

  return (
    <div className="artifacts-viewer">
      {warningsSection}
      <div
        className="artifact-switcher"
        role="group"
        aria-label="Available artifacts"
      >
        {availableArtifacts.map((artifact) => (
          <button
            key={artifact.name}
            type="button"
            className="artifact-switcher__button"
            aria-pressed={activeDescriptor.name === artifact.name}
            onClick={() => setSelectedArtifact(artifact.name)}
          >
            {artifact.label}
          </button>
        ))}
      </div>

      <div className="artifact-viewer__panel">
        <div className="artifact-viewer__bar">
          <span className="artifact-viewer__filename">
            {activeDescriptor.label}
          </span>
          <a
            className="artifact-viewer__raw-link"
            href={activeUrl}
            target="_blank"
            rel="noopener noreferrer"
          >
            Open raw ↗
          </a>
        </div>

        {activeDescriptor.kind === "pdf" && (
          <iframe
            className="artifact-frame"
            src={activeUrl}
            title={`${activeDescriptor.name} preview`}
          />
        )}

        {activeDescriptor.kind === "image" &&
          (imageError ? (
            <div className="artifact-viewer__state artifact-viewer__state--error" role="alert">
              Failed to load {activeDescriptor.name} preview. Use Open raw to inspect directly.
            </div>
          ) : (
            <div className="artifact-image-wrap">
              <img
                className="artifact-image"
                src={activeUrl}
                alt={`${activeDescriptor.name} preview`}
                onError={() => setImageError(true)}
              />
            </div>
          ))}

        {(activeDescriptor.kind === "text" || activeDescriptor.kind === "json") && (
          <>
            {textLoading ? (
              <div className="artifact-viewer__state" role="status">
                Loading {activeDescriptor.name}...
              </div>
            ) : textError ? (
              <div
                className="artifact-viewer__state artifact-viewer__state--error"
                role="alert"
              >
                {textError}
              </div>
            ) : formattedText ? (
              <>
                {formattedText.parseError && (
                  <div className="artifact-viewer__state artifact-viewer__state--warning" role="status">
                    {formattedText.parseError}
                  </div>
                )}
                <pre
                  className="artifact-text"
                  data-testid="artifact-text-content"
                >
                  <code>{formattedText.formattedText}</code>
                </pre>
              </>
            ) : null}
          </>
        )}
      </div>
    </div>
  );
}
