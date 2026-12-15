import type { SubmissionMode } from "../api/types";
import type { RunOptionsState } from "../domain/runs";

export interface RunOptionsPopoverProps {
  options: RunOptionsState;
  onChange: (next: RunOptionsState) => void;
  onReset: () => void;
  onClose: () => void;
}

export function RunOptionsPopover({
  options,
  onChange,
  onReset,
  onClose,
}: RunOptionsPopoverProps) {
  return (
    <section
      className="run-options-popover"
      aria-label="Run options"
      role="region"
    >
      <div className="run-options-popover__header">
        <span className="run-options-popover__title">Run options</span>
        <div className="run-options-popover__header-actions">
          <button
            type="button"
            className="btn-link"
            onClick={onReset}
          >
            Reset defaults
          </button>
          <button
            type="button"
            className="btn-link"
            onClick={onClose}
            aria-label="Close run options"
          >
            Close
          </button>
        </div>
      </div>

      <div className="run-options-popover__grid">
        <label className="run-options-field">
          <span className="run-options-field__label">Per-source limit</span>
          <input
            type="number"
            min={1}
            step={1}
            placeholder="All"
            aria-label="Per-source limit"
            className="run-options-field__input"
            value={options.perSourceLimit}
            onChange={(e) =>
              onChange({ ...options, perSourceLimit: e.target.value })
            }
          />
        </label>

        <label className="run-options-field">
          <span className="run-options-field__label">Limit</span>
          <input
            type="number"
            min={1}
            step={1}
            placeholder="All"
            aria-label="Limit"
            className="run-options-field__input"
            value={options.limit}
            onChange={(e) => onChange({ ...options, limit: e.target.value })}
          />
        </label>

        <label className="run-options-field run-options-field--full">
          <span className="run-options-field__label">Submit mode</span>
          <select
            aria-label="Submit mode"
            className="run-options-field__select"
            value={options.mode}
            onChange={(e) =>
              onChange({
                ...options,
                mode: e.target.value as SubmissionMode,
              })
            }
          >
            <option value="stop_before_submit">
              Stop before submit (safe)
            </option>
            <option value="live">Live submit</option>
          </select>
        </label>

        <label className="run-options-check">
          <input
            type="checkbox"
            checked={options.skipDiscover}
            onChange={(e) =>
              onChange({ ...options, skipDiscover: e.target.checked })
            }
          />
          <span>Skip discover</span>
        </label>

        <label className="run-options-check">
          <input
            type="checkbox"
            checked={options.headless}
            onChange={(e) =>
              onChange({ ...options, headless: e.target.checked })
            }
          />
          <span>Headless browser</span>
        </label>

        <label className="run-options-check">
          <input
            type="checkbox"
            checked={options.dryRunSubmit}
            onChange={(e) =>
              onChange({ ...options, dryRunSubmit: e.target.checked })
            }
          />
          <span>Dry-run submit (eval)</span>
        </label>
      </div>
    </section>
  );
}
