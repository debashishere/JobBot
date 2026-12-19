import type { CockpitConfigResponse } from "../api/types";
import { formatConfigRuleList } from "../domain/diagnostics";
import { SlideOverDrawer } from "./SlideOverDrawer";

export interface ConfigDrawerProps {
  loading: boolean;
  errorMessage: string | null;
  config: CockpitConfigResponse | null;
  onRetry: () => void;
  onClose: () => void;
}

export function ConfigDrawer({
  loading,
  errorMessage,
  config,
  onRetry,
  onClose,
}: ConfigDrawerProps) {
  return (
    <SlideOverDrawer
      title="Configuration"
      subtitle="Read-only sanitized runtime config (API key environment variable names only)."
      dialogLabel="Configuration"
      closeLabel="Close Config drawer"
      onClose={onClose}
    >
      {loading && (
        <div className="state-card" role="status">
          Loading configuration...
        </div>
      )}

      {errorMessage && (
        <div className="state-card state-card--error config-error" role="alert">
          <span>{errorMessage}</span>
          <button type="button" className="btn-run" onClick={onRetry}>
            Retry
          </button>
        </div>
      )}

      {config && (
        <div className="config-sections">
          <section className="config-section">
            <h3 className="config-section__title">Workspace & Storage Paths</h3>
            <dl className="config-kv-list">
              <div className="config-kv-item">
                <dt>Workspace</dt>
                <dd>
                  <code>{config.workspace_dir}</code>
                </dd>
              </div>
              <div className="config-kv-item">
                <dt>Master Profile</dt>
                <dd>
                  <code>{config.profile_path}</code>
                </dd>
              </div>
              <div className="config-kv-item">
                <dt>SQLite Queue DB</dt>
                <dd>
                  <code>{config.db_path}</code>
                </dd>
              </div>
              <div className="config-kv-item">
                <dt>Artifacts Dir</dt>
                <dd>
                  <code>{config.artifacts_dir}</code>
                </dd>
              </div>
              <div className="config-kv-item">
                <dt>Browser Profile Dir</dt>
                <dd>
                  <code>{config.browser_profile_dir}</code>
                </dd>
              </div>
            </dl>
          </section>

          <section className="config-section">
            <h3 className="config-section__title">
              Discovery & Matching Thresholds
            </h3>
            <dl className="config-kv-list">
              <div className="config-kv-item">
                <dt>Max posting age</dt>
                <dd>{config.max_age_days} days</dd>
              </div>
              <div className="config-kv-item">
                <dt>Min embedding similarity</dt>
                <dd>{config.matching.min_embedding_similarity}</dd>
              </div>
              <div className="config-kv-item">
                <dt>Min fit score</dt>
                <dd>{config.matching.min_fit_score}</dd>
              </div>
              <div className="config-kv-item">
                <dt>Top-K bullets</dt>
                <dd>{config.matching.top_k_bullets}</dd>
              </div>
            </dl>
          </section>

          <section className="config-section">
            <h3 className="config-section__title">Providers</h3>
            <ul className="config-list">
              <li className="config-list__item">
                <div className="config-list__headline">
                  <strong>Embedding</strong>
                  <span className="config-tag">
                    {config.providers.embedding.provider}
                  </span>
                </div>
                <p className="config-list__meta">
                  Model: <code>{config.providers.embedding.model}</code> ·
                  Dimensions:{" "}
                  {config.providers.embedding.dimensions ?? "Default"}
                </p>
              </li>

              <li className="config-list__item">
                <div className="config-list__headline">
                  <strong>Matching LLM</strong>
                  <span className="config-tag">
                    {config.providers.matching.provider}
                  </span>
                </div>
                <p className="config-list__meta">
                  Model: <code>{config.providers.matching.model}</code> · API
                  key env:{" "}
                  <code>
                    {config.providers.matching.api_key_env ?? "None"}
                  </code>
                </p>
              </li>

              <li className="config-list__item">
                <div className="config-list__headline">
                  <strong>Tailoring LLM</strong>
                  <span className="config-tag">
                    {config.providers.tailoring.provider}
                  </span>
                </div>
                <p className="config-list__meta">
                  Model: <code>{config.providers.tailoring.model}</code> · API
                  key env:{" "}
                  <code>
                    {config.providers.tailoring.api_key_env ?? "None"}
                  </code>
                </p>
              </li>
            </ul>
          </section>

          <section className="config-section">
            <h3 className="config-section__title">
              Job Sources ({config.sources.length})
            </h3>
            {config.sources.length === 0 ? (
              <p className="config-empty">No sources configured.</p>
            ) : (
              <ul className="config-list">
                {config.sources.map((src) => (
                  <li
                    key={`${src.type}:${src.name}`}
                    className="config-list__item"
                  >
                    <div className="config-list__headline">
                      <span>
                        <strong>{src.name}</strong>{" "}
                        <span className="config-source-type">({src.type})</span>
                      </span>
                      <span
                        className={`doctor-badge ${
                          src.enabled
                            ? "doctor-badge--pass"
                            : "doctor-badge--warn"
                        }`}
                      >
                        {src.enabled ? "Enabled" : "Disabled"}
                      </span>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section className="config-section">
            <h3 className="config-section__title">Auto-Approve Settings</h3>
            <dl className="config-kv-list">
              <div className="config-kv-item">
                <dt>Enabled</dt>
                <dd>{config.auto_approve.enabled ? "Yes" : "No"}</dd>
              </div>
              <div className="config-kv-item">
                <dt>Min fit score</dt>
                <dd>{config.auto_approve.min_fit_score}</dd>
              </div>
              <div className="config-kv-item">
                <dt>Allowed ATS</dt>
                <dd>
                  {formatConfigRuleList(config.auto_approve.allowed_ats)}
                </dd>
              </div>
              <div className="config-kv-item">
                <dt>Allowed companies</dt>
                <dd>
                  {formatConfigRuleList(config.auto_approve.allowed_companies)}
                </dd>
              </div>
            </dl>
          </section>
        </div>
      )}
    </SlideOverDrawer>
  );
}
