import { request } from "@/lib/api/client";

export const dataRoot = "/v1/admin/data";
export const countLabels = {
  fleet_devices: "登记设备",
  telemetry_events: "原始遥测",
  fleet_minutes: "分钟汇总",
  alerts: "告警",
  fleet_orders: "维修工单",
  investigation_run_log: "调查运行记录",
} as const;

export type Counts = Partial<Record<keyof typeof countLabels, number>>;
export interface Backup {
  id: string;
  created_at: number;
  bytes: number;
  changed: boolean;
  verified_at: number;
  drilled_at: number | null;
}
export interface Overview {
  engine: "sqlite" | "postgresql" | "other";
  online: boolean;
  database_bytes: number | null;
  free_bytes: number | null;
  reason: string;
  counts: Counts;
  items: Backup[];
}
export interface Result {
  id: string;
  counts: Counts;
  drilled?: boolean;
}
export interface Plan {
  preview_id: string;
  expires_at: number;
  bytes: number;
  days: number;
  protected_id: string | null;
  ids: string[];
  skipped: number;
}

function post<T>(path: string, body?: unknown) {
  return request<T>(dataRoot + path, { method: "POST", body, timeoutMs: 300_000 });
}

export const adminData = {
  overview: (signal?: AbortSignal) => request<Overview>(dataRoot, { signal, timeoutMs: 60_000 }),
  create: () => post<Result & { bytes: number }>("/backups"),
  check: (id: string, operation: "verify" | "drill") =>
    post<Result>("/backups/" + encodeURIComponent(id) + "/" + operation),
  preview: (days: number) => post<Plan>("/cleanup/preview", { days }),
  cleanup: (preview_id: string, confirm: string) =>
    post<{ removed: number; bytes: number }>("/cleanup", { preview_id, confirm }),
};

export function formatBytes(size: number | null) {
  if (size == null) return "—";
  const units = ["B", "KiB", "MiB", "GiB", "TiB"];
  let n = size;
  let index = 0;
  while (n >= 1024 && index < units.length - 1) {
    n /= 1024;
    index++;
  }
  return n.toLocaleString("zh-CN", { maximumFractionDigits: 1 }) + " " + units[index];
}

export function dataError(error: unknown) {
  const status = (error as { status?: number } | null)?.status;
  if (status === 401) return "登录已过期，请重新登录。";
  if (status === 403) return "仅本站管理员可访问数据管理。";
  if (status === 404) return "管理接口未启用或备份不存在，请刷新后核对。";
  if (status === 409) return "备份校验失败或清单已变化，请刷新后重新核对。";
  if (status === 422) return "请核对保留天数和确认内容。";
  return "无法确认操作结果，请先刷新并检查数据库连接、目录权限和可用空间。";
}
