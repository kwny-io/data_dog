import { request } from "./api/client";
export const root = "/v1/fleet";
export type Device = {
  serial: string;
  name: string;
  channel: "file" | "mqtt" | "http" | "dds";
  source: "simulation" | "live";
  topic: string;
  dds_condition?: string;
  firmware: string;
  enabled: boolean;
  temperature: number;
  current: number | null;
  torque: number | null;
  revision: number;
  last_seen: number;
  owner: string;
  id: string;
};
export type NodeInfo = {
  id: string;
  devices: string[];
  errors?: Record<string, string>;
  online: boolean;
  heartbeat: number;
  capacity: number;
  accepted: number;
  rejected: number;
  dropped: number;
  mqtt: boolean;
  dds: string;
  backlog?: number;
  backlog_bytes?: number;
  oldest_pending?: number;
  quarantined?: number;
  replayed?: number;
  duplicates?: number;
  spool_limit_bytes?: number;
  spool_used_bytes?: number;
  quarantine_evicted?: number;
  quarantine_bytes?: number;
  spool_id?: string;
  waiting_for_lease?: string[];
  diagnostics?: {
    interfaces: string[];
    interface: string;
    domain: number;
    sdk: boolean;
    mqtt_driver: boolean;
    mqtt_prefix: string;
  };
};
export type Order = {
  id: string;
  event_id: string;
  component: string;
  state: "open" | "assigned" | "review" | "closed";
  revision: number;
  owner: string;
  device_id: string;
  title: string;
  due: number;
  urgent: boolean;
  notice?: { state: string; at: number };
  history: {
    at: number; action: string; note: string; owner?: string;
    warning_id?: string; peak_event?: string; start?: number; peak?: number; signal?: string;
  }[];
};
export type Page<T> = { items: T[]; total: number };
export type Health = {
  component: string;
  score: number;
  level: "normal" | "watch" | "urgent";
  combined: boolean;
  plan: string[];
  metrics: Record<
    string,
    { value: number; limit: number; eta_h: number | null; over: boolean }
  >;
};
export type FleetWarning = {
  grouped?: boolean;
  group_id?: string;
  order_id?: string;
  event_id?: string;
  id: string;
  device_id: string;
  component: string;
  signal: string;
  level: "watch" | "urgent";
  state: "active" | "recovered" | "historical";
  start: number;
  last: number;
  recovered: number | null;
  peak: number;
  limit: number;
  count: number;
  combined: boolean;
  reason: string;
  replayed: boolean;
  acknowledged: number;
  peak_event: string;
};
export type Monitor = {
  score: number | null;
  level: "unknown" | "normal" | "watch" | "urgent";
  quality: {
    fresh: boolean;
    age_s: number | null;
    coverage: number;
    components: number;
    hz: number | null;
    missing: string[];
    issues: string[];
    last_event: number | null;
    last_receive: number | null;
    replayed: boolean;
  };
  warnings: FleetWarning[];
  active: number;
  updated: number;
};
export type History = {
  monitor?: Monitor | null;
  items: {
    event_id: string;
    occurred_at: string;
    component_ref: string;
    metrics: Record<string, number>;
  }[];
  device: Device | null;
  before: string | null;
  health: Health[];
};
export type Life = {
  eligible: number;
  minimum: number;
  cycles: number;
  median_h: number | null;
  p10_h: number;
  p90_h: number;
  validation_count: number;
  mae_h: number | null;
};
export const get = <T>(
  path: string,
  query?: Record<string, number | string | undefined>,
) => request<T>(root + path, { query });
export const post = <T>(path: string, body: unknown, deviceSn?: string) =>
  request<T>(root + path, {
    method: "POST",
    body,
    ctx: { deviceSn },
    timeoutMs: 60000,
  });
export const field =
  "min-w-0 w-full rounded-md border border-rule bg-panel px-3 py-2 text-sm text-ink";
export const link = "text-teal-600 hover:underline dark:text-teal-400";
export const card = "rounded-xl border border-rule bg-panel p-4 text-sm space-y-3";
export const stamp = (t: number) =>
  t ? new Date(t * 1000).toLocaleString("zh-CN", { hour12: false }) : "未收到采样";
export const detail = (id: string) =>
  ("/devices/" + encodeURIComponent(id)) as `/devices/${string}`;
export const environment = (d: Device) => (d.source === "live" ? "真机" : "仿真");
