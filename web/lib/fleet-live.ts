"use client";

import { useEffect, useState } from "react";
import { API_BASE_URL, request } from "./api/client";
import { root, type History } from "./fleet";
import type { Sample } from "./telemetry-replay";

export function toSamples(items: History["items"], device: string, firmware: string) {
  const rows: Sample[] = [];
  for (const r of items) {
    const time = Date.parse(r.occurred_at);
    const value = r.metrics?.temperature;
    if (!Number.isFinite(time) || value == null || !Number.isFinite(value)) continue;
    rows.push({
      id: r.event_id,
      part: r.component_ref,
      time,
      value,
      device,
      firmware,
      raw: "",
      ...Object.fromEntries(
        ["q", "roll", "pitch", "yaw", "current", "torque"]
          .filter((k) => Number.isFinite(r.metrics[k]))
          .map((k) => [k, r.metrics[k]]),
      ),
    });
  }
  return rows.sort((a, b) => a.time - b.time);
}

type Snapshot = Pick<History, "device" | "health" | "monitor" | "items">;
type State = {
  transport: "connecting" | "stream" | "polling" | "offline";
  snapshot?: Snapshot;
  rows: Sample[];
};

const initial: State = { transport: "connecting", rows: [] };
const windowSize = 1200;

// Keep stream data separate from paged history. Reconnecting may repeat the last
// frame, and a catch-up batch can overlap the fallback HTTP response.
function append(current: Sample[], data: Snapshot) {
  const d = data.device!;
  if (!d.enabled || d.channel === "file") return [];
  const last = data.monitor?.quality.last_event;
  if (last == null) return [];
  const items = data.items.filter(({ occurred_at, metrics }) =>
    metrics?._fleet_revision === d.revision &&
    metrics._fleet_replayed === 0 &&
    Date.parse(occurred_at) <= Math.ceil(last * 1000),
  );
  if (!items.length) return current;
  const rows = new Map(current.map((r) => [r.id, r]));
  for (const sample of toSamples(items, d.id, d.firmware)) {
    rows.set(sample.id, sample);
  }
  return Array.from(rows.values()).sort((a, b) => a.time - b.time).slice(-windowSize);
}

export function useLiveFrames(id: string, enabled: boolean) {
  const [state, set] = useState<State>(initial);

  useEffect(() => {
    set(initial);
    if (!enabled) return;
    const base = root + "/devices/" + encodeURIComponent(id);
    let stopped = false;
    let source: EventSource | undefined;
    let retry: number | undefined, watchdog: number | undefined;
    let pollTimer: number | undefined;
    let controller: AbortController | undefined;
    let delay = 3000;

    function accept(data: Snapshot, transport: "polling" | "stream") {
      if (data.device?.id !== id || !data.monitor || !Array.isArray(data.items) || !Array.isArray(data.health)) {
        throw Error("设备快照不匹配");
      }
      set((prev) => ({
        transport,
        snapshot: data,
        rows: append(prev.snapshot?.device?.revision === data.device?.revision ? prev.rows : [], data),
      }));
    }

    function stopPolling() {
      window.clearTimeout(pollTimer);
      pollTimer = undefined;
      controller?.abort();
      controller = undefined;
    }

    async function poll() {
      pollTimer = undefined;
      const pending = new AbortController();
      controller = pending;
      try {
        const data = await request<History>(base + "/history", {
          signal: pending.signal,
          query: { limit: 240 },
          timeoutMs: 10000,
        });
        if (!stopped && controller === pending) accept(data, "polling");
      } catch {
        if (!stopped && controller === pending) set((s) => ({ ...s, transport: "offline" }));
      } finally {
        if (!stopped && controller === pending) {
          controller = undefined;
          pollTimer = window.setTimeout(poll, 3000);
        }
      }
    }

    function fallback() {
      if (stopped) return;
      window.clearTimeout(watchdog);
      source?.close();
      source = undefined;
      if (!controller && pollTimer == null) {
        set((s) => ({ ...s, transport: "offline" }));
        void poll();
      }
      if (typeof EventSource !== "undefined") {
        window.clearTimeout(retry);
        retry = window.setTimeout(connect, delay);
        delay = Math.min(30000, delay * 2);
      }
    }

    function connect() {
      if (stopped) return;
      try {
        const stream = new EventSource(API_BASE_URL + base + "/stream");
        source = stream;
        watchdog = window.setTimeout(fallback, 15000);
        stream.onmessage = (event) => {
          if (stopped || source !== stream) return;
          try {
            accept(JSON.parse(event.data), "stream");
            stopPolling();
            delay = 3000;
            // Healthy idle streams send a status packet at least every 10 seconds.
            window.clearTimeout(watchdog);
            watchdog = window.setTimeout(fallback, 23000);
          } catch {
            fallback();
          }
        };
        stream.onerror = () => {
          if (source === stream) fallback();
        };
      } catch {
        fallback();
      }
    }

    connect();
    return () => {
      stopped = true;
      window.clearTimeout(retry);
      window.clearTimeout(watchdog);
      source?.close();
      stopPolling();
    };
  }, [enabled, id]);

  return enabled && (!state.snapshot || state.snapshot.device?.id === id) ? state : initial;
}
