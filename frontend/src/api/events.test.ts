import { describe, expect, it, vi } from "vitest";
import {
  subscribeToCockpitEvents,
  type EventSourceLike,
  type SseConnectionState,
} from "./events";
import type { CockpitSseEvent } from "./types";

class MockEventSource implements EventSourceLike {
  readonly url: string;
  readyState = 0;
  onopen: ((ev: Event) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;
  closed = false;
  private listeners = new Map<string, Set<(ev: MessageEvent) => void>>();

  constructor(url: string) {
    this.url = url;
  }

  addEventListener(type: string, listener: (ev: MessageEvent) => void): void {
    let set = this.listeners.get(type);
    if (!set) {
      set = new Set();
      this.listeners.set(type, set);
    }
    set.add(listener);
  }

  removeEventListener(type: string, listener: (ev: MessageEvent) => void): void {
    this.listeners.get(type)?.delete(listener);
  }

  close(): void {
    this.closed = true;
    this.readyState = 2;
  }

  emitOpen(): void {
    this.readyState = 1;
    this.onopen?.(new Event("open"));
  }

  emitError(readyState: number): void {
    this.readyState = readyState;
    this.onerror?.(new Event("error"));
  }

  emitEvent(type: string, data: unknown): void {
    const raw = typeof data === "string" ? data : JSON.stringify(data);
    const event = new MessageEvent(type, { data: raw });
    for (const listener of this.listeners.get(type) ?? []) {
      listener(event);
    }
  }
}

describe("subscribeToCockpitEvents", () => {
  it("tracks connection state, dispatches typed SSE events, ignores malformed payloads, and closes on cleanup", () => {
    let source: MockEventSource | null = null;
    const states: SseConnectionState[] = [];
    const events: CockpitSseEvent[] = [];

    const unsubscribe = subscribeToCockpitEvents({
      url: "/api/events",
      createEventSource: (url) => {
        source = new MockEventSource(url);
        return source;
      },
      onConnectionChange: (state) => states.push(state),
      onEvent: (event) => events.push(event),
    });

    expect(source).not.toBeNull();
    expect(source!.url).toBe("/api/events");
    expect(states).toEqual(["connecting"]);

    source!.emitOpen();
    expect(states).toEqual(["connecting", "connected"]);

    source!.emitEvent("run_started", {
      run_id: "run_1",
      kind: "discover",
      params: { per_source_limit: 5 },
    });
    source!.emitEvent("application_updated", "{bad-json");
    source!.emitEvent("run_finished", {
      run_id: "run_1",
      kind: "discover",
      status: "completed",
      summary: { total_discovered: 3, total_enqueued: 2 },
      error: null,
    });

    expect(events).toEqual([
      {
        type: "run_started",
        data: {
          run_id: "run_1",
          kind: "discover",
          params: { per_source_limit: 5 },
        },
      },
      {
        type: "run_finished",
        data: {
          run_id: "run_1",
          kind: "discover",
          status: "completed",
          summary: { total_discovered: 3, total_enqueued: 2 },
          error: null,
        },
      },
    ]);

    source!.emitError(0);
    expect(states).toEqual(["connecting", "connected", "reconnecting"]);

    source!.emitError(2);
    expect(states).toEqual([
      "connecting",
      "connected",
      "reconnecting",
      "disconnected",
    ]);

    unsubscribe();
    expect(source!.closed).toBe(true);
  });

  it("reports disconnected cleanly when EventSource is unavailable", () => {
    const states: SseConnectionState[] = [];
    const onEvent = vi.fn();

    const unsubscribe = subscribeToCockpitEvents({
      createEventSource: null,
      onConnectionChange: (state) => states.push(state),
      onEvent,
    });

    expect(states).toEqual(["disconnected"]);
    expect(onEvent).not.toHaveBeenCalled();
    expect(() => unsubscribe()).not.toThrow();
  });
});
