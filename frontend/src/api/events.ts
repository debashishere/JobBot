import { parseSseEvent } from "../domain/runs";
import type { CockpitSseEvent } from "./types";

export type SseConnectionState =
  | "connecting"
  | "connected"
  | "reconnecting"
  | "disconnected";

export interface EventSourceLike {
  readonly readyState: number;
  onopen: ((ev: Event) => void) | null;
  onerror: ((ev: Event) => void) | null;
  addEventListener(type: string, listener: (ev: MessageEvent) => void): void;
  removeEventListener(type: string, listener: (ev: MessageEvent) => void): void;
  close(): void;
}

export type EventSourceFactory = (url: string) => EventSourceLike;

export interface SubscribeToCockpitEventsOptions {
  url?: string;
  createEventSource?: EventSourceFactory | null;
  onConnectionChange: (state: SseConnectionState) => void;
  onEvent: (event: CockpitSseEvent) => void;
}

const SUBSCRIBED_EVENT_NAMES = [
  "run_started",
  "discovery_source_completed",
  "application_updated",
  "handoff_required",
  "handoff_resolved",
  "run_finished",
  "heartbeat",
] as const;

const EVENT_SOURCE_CLOSED = 2;

export function subscribeToCockpitEvents(
  options: SubscribeToCockpitEventsOptions,
): () => void {
  const {
    url = "/api/events",
    createEventSource,
    onConnectionChange,
    onEvent,
  } = options;

  const factory: EventSourceFactory | null =
    createEventSource === null
      ? null
      : (createEventSource ??
        (typeof EventSource !== "undefined"
          ? (targetUrl: string) => new EventSource(targetUrl)
          : null));

  if (!factory) {
    onConnectionChange("disconnected");
    return () => {};
  }

  onConnectionChange("connecting");
  const source = factory(url);
  let disposed = false;

  source.onopen = () => {
    if (!disposed) {
      onConnectionChange("connected");
    }
  };

  source.onerror = () => {
    if (disposed) {
      return;
    }
    if (source.readyState === EVENT_SOURCE_CLOSED) {
      onConnectionChange("disconnected");
    } else {
      onConnectionChange("reconnecting");
    }
  };

  const listeners = new Map<string, (ev: MessageEvent) => void>();
  for (const eventName of SUBSCRIBED_EVENT_NAMES) {
    const listener = (ev: MessageEvent) => {
      if (disposed) {
        return;
      }
      const rawData = typeof ev.data === "string" ? ev.data : "";
      const parsed = parseSseEvent(eventName, rawData);
      if (parsed) {
        onEvent(parsed);
      }
    };
    listeners.set(eventName, listener);
    source.addEventListener(eventName, listener);
  }

  return () => {
    if (disposed) {
      return;
    }
    disposed = true;
    source.onopen = null;
    source.onerror = null;
    for (const [eventName, listener] of listeners) {
      source.removeEventListener(eventName, listener);
    }
    source.close();
  };
}
