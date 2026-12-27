import { ApiError } from "@/lib/api/client";

export const periods = [
  ["day", "日报"], ["week", "周报"], ["month", "月报"], ["range", "自定义区间"],
] as const;
export type Period = (typeof periods)[number][0];

export const columns = [
  ["warnings", "监测预警"], ["urgent", "紧急预警"], ["alerts", "新增告警"],
  ["critical", "严重告警"], ["orders_updated", "更新工单"], ["orders_closed", "其中已关闭"],
] as const;
export type Counts = Record<(typeof columns)[number][0], number>;
export type Report = {
  period: Period;
  start: string;
  end: string;
  generated_at: string;
  inventory: { total: number; enabled: number; live: number; simulation: number };
  totals: Counts;
  days: (Counts & { date: string })[];
};

export const results = {
  allowed: "成功", denied: "拒绝", error: "失败", other: "其他",
} as const;
export type Outcome = keyof typeof results;
export type AuditPage = {
  items: { ts: number; actor: string; action: string; outcome: Outcome }[];
  counts: Partial<Record<Outcome, number>>;
  offset: number;
  limit: number;
  total: number;
  has_more: boolean;
};

export function failureHint(error: unknown) {
  if (error instanceof ApiError) {
    if (error.status === 401) return "登录已失效，请重新登录。";
    if (error.status === 403) return "当前账号没有此页面的访问权限。";
    if (error.status === 422) return "请检查筛选条件和日期范围。";
  }
  return "请检查服务连接，稍后重试。";
}

// Keep date labels independent of the workstation's local time zone.
export function siteTime(ms: number) {
  const shifted = new Date(ms + 8 * 3600000);
  return Number.isFinite(shifted.getTime())
    ? shifted.toISOString().slice(0, 19).replace("T", " ")
    : "—";
}

function csvCell(value: string | number) {
  const text = String(value).replace(/[\t\r\n]/g, " ");
  // RFC-style quoting alone does not suppress spreadsheet formulas.
  const safe = /^[=+\-@＝＋－＠]/u.test(text.trimStart()) ? "'" + text : text;
  return '"' + safe.replaceAll('"', '""') + '"';
}

export function reportCsv(report: Report) {
  const inventory = report.inventory;
  const values = (row: Counts) => columns.map(([key]) => row[key]);
  const rows = [
    ["范围", "日期（北京时间）", ...columns.map(([, name]) => name),
      "当前登记设备", "当前启用设备", "当前真机", "当前仿真", "生成时间（北京时间）"],
    ["汇总", report.start + " 至 " + report.end, ...values(report.totals),
      inventory.total, inventory.enabled, inventory.live, inventory.simulation,
      siteTime(Date.parse(report.generated_at))],
    ...report.days.map(day => ["按日", day.date, ...values(day), "", "", "", "", ""]),
  ];
  return "\uFEFF" + rows.map(row => row.map(csvCell).join(",")).join("\r\n") + "\r\n";
}

export function downloadReport(report: Report) {
  const file = new Blob([reportCsv(report)], { type: "text/csv;charset=utf-8" });
  const href = URL.createObjectURL(file);
  const anchor = document.createElement("a");
  anchor.href = href;
  anchor.download = ("data-dog-" + report.start + "_" + report.end).replace(/[^a-z0-9_-]/g, "") + ".csv";
  try {
    document.body.appendChild(anchor);
    anchor.click();
  } finally {
    anchor.remove();
    window.setTimeout(URL.revokeObjectURL.bind(URL), 1000, href);
  }
}
