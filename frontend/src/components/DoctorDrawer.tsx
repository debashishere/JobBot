import type { DoctorReportResponse } from "../api/types";
import { DOCTOR_STATUS_META, formatLatencyMs } from "../domain/diagnostics";
import { SlideOverDrawer } from "./SlideOverDrawer";

export interface DoctorDrawerProps {
  checkProviders: boolean;
  checkSources: boolean;
  loading: boolean;
  errorMessage: string | null;
  report: DoctorReportResponse | null;
  onToggleProviders: (checked: boolean) => void;
  onToggleSources: (checked: boolean) => void;
  onRunDoctor: () => void;
  onClose: () => void;
}

export function DoctorDrawer({
  checkProviders,
  checkSources,
  loading,
  errorMessage,
  report,
  onToggleProviders,
  onToggleSources,
  onRunDoctor,
  onClose,
}: DoctorDrawerProps) {
  return (
    <SlideOverDrawer
      title="Doctor preflight"
      subtitle="Inspect environment, queue schema, Chromium, and optional live probes."
      dialogLabel="Doctor preflight"
      closeLabel="Close Doctor drawer"
      onClose={onClose}
    >
      <div className="doctor-controls">
        <div className="doctor-controls__toggles">
          <label className="doctor-toggle">
            <input
              type="checkbox"
              checked={checkProviders}
              disabled={loading}
              onChange={(event) => onToggleProviders(event.target.checked)}
            />
            <span>
              Probe providers (<code>check_providers</code>)
            </span>
          </label>

          <label className="doctor-toggle">
            <input
              type="checkbox"
              checked={checkSources}
              disabled={loading}
              onChange={(event) => onToggleSources(event.target.checked)}
            />
            <span>
              Probe sources (<code>check_sources</code>)
            </span>
          </label>
        </div>

        <button
          type="button"
          className="btn-run btn-run--primary"
          disabled={loading}
          onClick={onRunDoctor}
        >
          Run Doctor
        </button>
      </div>

      {loading && (
        <div className="state-card" role="status">
          Running preflight checks...
        </div>
      )}

      {errorMessage && (
        <div className="state-card state-card--error" role="alert">
          {errorMessage}
        </div>
      )}

      {report && (
        <>
          <div className="doctor-summary" aria-label="Doctor summary">
            <span className="doctor-summary__pill doctor-badge--pass">
              {report.summary.passed} passed
            </span>
            <span className="doctor-summary__pill doctor-badge--warn">
              {report.summary.warned} warned
            </span>
            <span className="doctor-summary__pill doctor-badge--fail">
              {report.summary.failed} failed
            </span>
          </div>

          <ul className="doctor-check-list" aria-label="Preflight checks">
            {report.checks.map((check) => {
              const statusMeta = DOCTOR_STATUS_META[check.status];
              const latency = formatLatencyMs(check.latency_ms);
              return (
                <li key={check.name} className="doctor-check-item">
                  <div className="doctor-check-item__header">
                    <div className="doctor-check-item__identity">
                      <span className={`doctor-badge ${statusMeta.toneClass}`}>
                        {statusMeta.label}
                      </span>
                      <code className="doctor-check-item__name">
                        {check.name}
                      </code>
                    </div>
                    {latency && (
                      <span className="doctor-check-item__latency">
                        {latency}
                      </span>
                    )}
                  </div>
                  <p className="doctor-check-item__summary">{check.summary}</p>
                  {check.remediation && (
                    <p className="doctor-check-item__remediation">
                      <strong>Remediation:</strong> {check.remediation}
                    </p>
                  )}
                </li>
              );
            })}
          </ul>
        </>
      )}

      {!loading && !errorMessage && !report && (
        <div className="state-card">
          Select optional probes above and click Run Doctor to run preflight
          diagnostics.
        </div>
      )}
    </SlideOverDrawer>
  );
}
