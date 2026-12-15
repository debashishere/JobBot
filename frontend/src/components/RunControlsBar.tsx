import { useState } from "react";
import type { SseConnectionState } from "../api/events";
import type { RunKind } from "../api/types";
import { DEFAULT_RUN_OPTIONS, type RunOptionsState } from "../domain/runs";
import { RunOptionsPopover } from "./RunOptionsPopover";

export interface RunControlsBarProps {
  options: RunOptionsState;
  locked: boolean;
  sseState: SseConnectionState;
  confirmLiveSubmitOpen: boolean;
  onOptionsChange: (next: RunOptionsState) => void;
  onTriggerRun: (kind: RunKind) => void;
  onConfirmLiveSubmit: () => void;
  onCancelLiveSubmit: () => void;
}

const SSE_LABELS: Record<SseConnectionState, string> = {
  connecting: "Connecting",
  connected: "Live",
  reconnecting: "Reconnecting",
  disconnected: "Offline",
};

export function RunControlsBar({
  options,
  locked,
  sseState,
  confirmLiveSubmitOpen,
  onOptionsChange,
  onTriggerRun,
  onConfirmLiveSubmit,
  onCancelLiveSubmit,
}: RunControlsBarProps) {
  const [optionsOpen, setOptionsOpen] = useState(false);

  return (
    <section
      className="run-controls-bar"
      aria-label="Run controls"
      role="region"
    >
      <span
        className={`sse-indicator sse-indicator--${sseState}`}
        role="status"
        aria-label={`SSE connection: ${SSE_LABELS[sseState]}`}
      >
        <span className="sse-indicator__dot" aria-hidden="true" />
        {SSE_LABELS[sseState]}
      </span>

      <div className="run-controls-bar__buttons">
        <button
          type="button"
          className="btn-run"
          disabled={locked}
          onClick={() => onTriggerRun("discover")}
        >
          Discover
        </button>
        <button
          type="button"
          className="btn-run"
          disabled={locked}
          onClick={() => onTriggerRun("pipeline")}
        >
          Pipeline
        </button>
        <button
          type="button"
          className={
            options.mode === "live" ? "btn-run btn-run--danger" : "btn-run btn-run--primary"
          }
          disabled={locked}
          onClick={() => onTriggerRun("submit")}
        >
          Submit
        </button>
        <button
          type="button"
          className="btn-run"
          disabled={locked}
          onClick={() => onTriggerRun("eval")}
        >
          Eval
        </button>
        <button
          type="button"
          className="btn-run btn-run--options"
          aria-expanded={optionsOpen}
          onClick={() => setOptionsOpen((open) => !open)}
        >
          Run options
        </button>
      </div>

      {optionsOpen && (
        <RunOptionsPopover
          options={options}
          onChange={onOptionsChange}
          onReset={() => onOptionsChange(DEFAULT_RUN_OPTIONS)}
          onClose={() => setOptionsOpen(false)}
        />
      )}

      {confirmLiveSubmitOpen && (
        <div
          className="run-live-confirm"
          role="alertdialog"
          aria-label="Confirm live submission"
        >
          <p className="run-live-confirm__text">
            Live mode will submit real applications in ATS portals. Proceed?
          </p>
          <div className="run-live-confirm__actions">
            <button
              type="button"
              className="btn-run"
              onClick={onCancelLiveSubmit}
            >
              Cancel
            </button>
            <button
              type="button"
              className="btn-run btn-run--danger"
              disabled={locked}
              onClick={onConfirmLiveSubmit}
            >
              Confirm live submit
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
