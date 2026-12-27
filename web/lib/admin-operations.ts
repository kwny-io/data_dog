export interface Capacity {
  percent: number;
  total_bytes: number;
  available_bytes: number;
}

export interface Collector {
  id: string;
  state: "online" | "offline" | "stopped" | "unknown";
  heartbeat_age_seconds: number | null;
  backlog: number | null;
  oldest_age_seconds: number | null;
  quarantined: number | null;
  used_bytes: number | null;
  limit_bytes: number | null;
  issues: string[];
}

export interface OperationsSnapshot {
  ok: boolean;
  at: number;
  status: "healthy" | "partial" | "warning" | "critical";
  alerts: { code: string; level: "critical" | "warning"; message: string }[];
  cpu: { percent: number | null; pending: boolean; logical_cores: number | null };
  memory: Capacity | null;
  disk: Capacity | null;
  process: {
    pid: number;
    uptime_seconds: number;
    rss_bytes: number | null;
    python_threads: number;
    cpu_seconds: number;
  };
  database: { available: boolean; engine: "sqlite" | "postgresql" | null; latency_ms: number | null };
  collectors: {
    nodes: Collector[];
    online: number;
    online_backlog: number | null;
    truncated: boolean;
  } | null;
}

export function refreshSeconds(value: unknown) {
  return typeof value === "number" && Number.isFinite(value) && value >= 1 && value <= 86400
    ? value
    : 15;
}

export function storage(bytes: number | null) {
  if (bytes == null) return "未上报";
  const units = ["B", "KiB", "MiB", "GiB", "TiB"];
  let size = bytes;
  let i = 0;
  while (size >= 1024 && i < units.length - 1) {
    size /= 1024;
    i++;
  }
  return size.toLocaleString("zh-CN", { maximumFractionDigits: 1 }) + " " + units[i];
}

export function age(seconds: number | null) {
  if (seconds == null) return "未知";
  if (seconds < 60) return seconds + " 秒";
  if (seconds < 3600) return Math.floor(seconds / 60) + " 分 " + (seconds % 60) + " 秒";
  if (seconds < 86400) return Math.floor(seconds / 3600) + " 小时 " + Math.floor((seconds % 3600) / 60) + " 分";
  return Math.floor(seconds / 86400) + " 天 " + Math.floor((seconds % 86400) / 3600) + " 小时";
}
