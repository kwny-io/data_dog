import { request } from "@/lib/api/client";

export const checkLabels = {
  application: ["运行版本", "核对 API 声明版本与加载的软件包版本。"],
  migration: ["数据库迁移", "数据库修订号须与运行版本的迁移目标一致，启动迁移不能有失败记录。"],
  selection: ["发布选择", "核对运维目录的已选版本与运行版本，首次接入需先登记当前版本。"],
  package: ["离线发布包", "在维护机复核独立取得的 SHA-256，并验证当前暂存目录。"],
  backup: ["升级前备份", "冻结写入，创建并验证本次备份，在隔离环境完成恢复演练。"],
} as const;

export const actionLabels = {
  init: "初始化目录", backup: "备份 SQLite", stage: "暂存发布包",
  activate: "选择新版本", rollback: "选择上一版",
};
export const migrationLabels = {
  current: "已同步", unversioned: "未登记版本", pending: "待迁移", missing: "未找到库文件",
  unknown_revision: "修订号未知", unavailable: "无法核对",
};
export type VersionReport = {
  app_version: string;
  api_version: string;
  database: {
    engine: "sqlite" | "postgresql" | "other" | "unknown";
    status: keyof typeof migrationLabels;
    revision: string | null;
    target: string | null;
    auto_migrate: boolean;
    startup: "failed" | "completed" | "unrecorded";
  };
  release: {
    status: "available" | "unavailable" | "unconfigured";
    current: string | null;
    previous: string | null;
    staged: string | null;
    actions: { action: keyof typeof actionLabels; version: string | null; at: number }[];
  };
  checks: { item: keyof typeof checkLabels; state: "pass" | "blocked" | "review" | "missing" }[];
};

export function getVersions(signal?: AbortSignal) {
  return request<VersionReport>("/v1/admin/versions", { signal });
}

export function plan(report: VersionReport, rollback: boolean) {
  const { release, database } = report;
  const target = rollback ? release.previous : release.staged;
  const selected = release.current ?? "尚未登记";
  const backup = database.engine === "sqlite"
    ? "使用 release_admin.py backup 创建 SQLite 快照，另存摘要和副本。"
    : database.engine === "postgresql"
      ? "使用 pilot_backup.py 创建并校验 PostgreSQL 备份，在隔离环境演练恢复。"
      : "请先核对数据库类型和适用的备份方式。";
  return [
    ["核对目标", target ? `当前选择 ${selected}，目标为 ${target}。核对制品和数据库兼容性。`
      : rollback ? "没有已登记的上一版，暂停回退。" : "还没有暂存版本，请先用可信摘要校验并暂存离线包。"],
    ["保留恢复点", "暂停写入并排空任务。" + backup],
    rollback
      ? ["回退选择", "在维护机用 rollback 选择上一版。若旧程序无法读取新库，先在独立库验证升级前的备份并制定数据补偿方案。"]
      : ["选择与迁移", "在维护机用 activate 核对当前版本和备份摘要。准备独立运行环境，用目标版本执行一次迁移。"],
    ["重启并复核", "按已选版本重新部署 API 与控制台。检查就绪探针、运行版本、数据库修订号和业务读写，再恢复流量。"],
  ] as const;
}
