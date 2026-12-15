import type {
  ActiveRunState,
  DiscoverySourceCompletedEvent,
  RunFinishedEvent,
  RunKind,
} from "../api/types";
import { formatRunSummary } from "../domain/runs";

export interface LiveRunStripProps {
  activeRun: ActiveRunState | null;
  lastFinished: RunFinishedEvent | null;
  discoverySources: readonly DiscoverySourceCompletedEvent[];
  onDismiss: () => void;
}

function formatRunLabel(kind: RunKind): string {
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

export function LiveRunStrip({
  activeRun,
  lastFinished,
  discoverySources,
  onDismiss,
}: LiveRunStripProps) {
  if (!activeRun && !lastFinished && discoverySources.length === 0) {
    return null;
  }

  const isFailed = !activeRun && lastFinished?.status === "failed";
  const stripClass = isFailed
    ? "live-run-strip live-run-strip--error"
    : "live-run-strip";

  let headline = "";
  if (activeRun) {
    headline = `${formatRunLabel(activeRun.kind)} running...`;
  } else if (lastFinished) {
    headline = formatRunSummary(
      lastFinished.kind,
      lastFinished.status,
      lastFinished.summary,
      lastFinished.error,
    );
  }

  return (
    <section
      className={stripClass}
      role="region"
      aria-label="Live run progress"
    >
      <div className="live-run-strip__header">
        <div className="live-run-strip__headline">
          {activeRun && <span className="live-run-strip__dot" aria-hidden="true" />}
          <span>{headline}</span>
        </div>
        {!activeRun && (
          <button
            type="button"
            className="btn-link"
            onClick={onDismiss}
          >
            Dismiss
          </button>
        )}
      </div>

      {discoverySources.length > 0 && (
        <ul className="live-run-sources" aria-label="Discovery source summaries">
          {discoverySources.map((src) => (
            <li
              key={`${src.run_id}:${src.source}`}
              className={
                src.error
                  ? "live-run-source live-run-source--error"
                  : "live-run-source"
              }
            >
              <span className="live-run-source__name">{src.source}</span>
              {src.error ? (
                <span className="live-run-source__stats">{src.error}</span>
              ) : (
                <span className="live-run-source__stats">
                  {src.discovered} discovered, {src.enqueued} enqueued,{" "}
                  {src.deduplicated} dedup, {src.filtered_stale} stale
                </span>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
