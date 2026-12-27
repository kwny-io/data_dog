"use client";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { actionLabels, checkLabels, getVersions, migrationLabels, plan, type VersionReport } from "@/lib/admin-versions";
import { ApiError } from "@/lib/api/client";
import { formatTime } from "@/lib/domain";
import { humanize } from "@/lib/errors";
import consolePackage from "../package.json";
import { ConsoleIcon } from "./ConsoleIcon";
import { PageHeading, QuietState, StatGrid, ViewTabs } from "./Workspace";
import { Badge, DataTable, ErrorState, Panel, SkeletonRows, Td, Th } from "./ui/primitives";

type View = "summary" | "upgrade" | "rollback";
const checks = {
  pass: ["通过", "confirmed"], blocked: ["阻塞", "critical"],
  review: ["人工核对", "warning"], missing: ["未暂存", "suppressed"],
} as const;
const engines = { postgresql: "PostgreSQL", sqlite: "SQLite", other: "其他数据库", unknown: "未知" };
const startup = { failed: "启动迁移失败", completed: "启动迁移完成", unrecorded: "无启动迁移记录" };

export function AdminVersions() {
  const [view, setView] = useState<View>("summary");
  const result = useQuery({
    queryKey: ["admin", "versions"],
    queryFn: ({ signal }) => getVersions(signal),
    retry: false, gcTime: 0,
  });
  const error = result.error;
  const message = humanize(error instanceof ApiError && error.status === 403
    ? new ApiError({ code: "denied", status: 403 }) : error);
  return (
    <div>
      <PageHeading title="版本管理" hint="核对运行程序、数据库和发布目录。实际切换由运维人员在维护机执行。">
        <button type="button" onClick={() => void result.refetch()} disabled={result.isFetching}>
          <ConsoleIcon name="refresh" />{result.isFetching ? "刷新中…" : "刷新状态"}
        </button>
        <button type="button" className="dd-primary" onClick={() => setView("upgrade")} disabled={!result.isSuccess}>
          <ConsoleIcon name="check" />升级前检查
        </button>
      </PageHeading>
      <ViewTabs<View> label="版本视图" active={view} onChange={setView}
        items={[["summary", "运行概览"], ["upgrade", "升级计划"], ["rollback", "回退计划"]]} />
      {result.isPending ? <SkeletonRows rows={5} /> : result.isError ? (
        <ErrorState title={message.title} hint={message.hint}
          onRetry={message.retryable ? () => void result.refetch() : undefined} />
      ) : <Inventory data={result.data} view={view} />}
    </div>
  );
}

function Inventory({ data, view }: { data: VersionReport; view: View }) {
  const { database, release } = data;
  const blocked = data.checks.some(item => item.state === "blocked");
  const mismatch = !!release.current && release.current !== data.app_version;
  const unavailable = release.status === "unavailable";
  return (
    <div className="dd-overview">
      <StatGrid cards={[
        ["code", "运行版本", data.app_version, "当前 API 进程的软件包"],
        ["stack", "数据库迁移", migrationLabels[database.status], engines[database.engine]],
        ["archive", "已选版本", release.current ?? "—", unavailable ? "发布目录不可读" : "供下次部署使用"],
        ["time", "上一版本", release.previous ?? "—", "可供核对的回退目标"],
      ]} />
      <section className="dd-card dd-section space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2>发布状态</h2>
          <Badge dot tone={blocked ? "critical" : unavailable || mismatch ? "warning" : "primary"}>
            {blocked ? "升级受阻" : mismatch ? "版本不一致" : "只读核对"}
          </Badge>
        </div>
        <p className="text-sm text-ink-muted">
          {unavailable ? "发布记录无法读取，请在维护机检查目录和记录完整性。"
            : release.status === "unconfigured" ? "尚未接入独立发布目录，请先在维护机初始化并登记当前发布包。"
            : mismatch ? "运行版本与已选版本不同。请检查实际部署和重启结果。"
            : "选择版本不会自动替换运行中的进程。即使版本号相同，也请核对制品和重启结果。"}
        </p>
        <dl className="grid grid-cols-2 gap-4 text-sm xl:grid-cols-4">
          {[
            ["API 声明版本", data.api_version], ["暂存版本", release.staged ?? "未登记"],
            ["数据库修订号", database.revision ?? "未读到"], ["运行程序迁移目标", database.target ?? "未读到"],
          ].map(([label, value]) => (
            <div key={label}>
              <dt className="text-ink-muted">{label}</dt>
              <dd className="reading mt-1 break-all font-medium">{value}</dd>
            </div>
          ))}
        </dl>
        <p className="text-sm text-ink-muted">
          控制台构建版本 {consolePackage.version} · 自动迁移{database.auto_migrate ? "已开启" : "已关闭"} · {startup[database.startup]}
        </p>
      </section>
      {view === "summary" ? (
        <Panel title="本地发布记录" subtitle="最近 10 次成功操作，仅反映运维工具写入的记录。">
          {release.actions.length ? (
            <DataTable head={<><Th>本机时间</Th><Th>操作</Th><Th>关联版本</Th></>}>
              {release.actions.map((action, i) => (
                <tr key={i} className="border-b border-rule hover:bg-paper-sunken/60">
                  <Td>{formatTime(action.at)}</Td><Td>{actionLabels[action.action]}</Td>
                  <Td>{action.version ?? "—"}</Td>
                </tr>
              ))}
            </DataTable>
          ) : <QuietState icon="archive">{unavailable ? "无法核对发布记录" : "暂无发布记录"}</QuietState>}
        </Panel>
      ) : (
        <>
          {view === "upgrade" && <Panel title="升级前检查" subtitle="迁移检查针对运行版本。新包兼容性、备份和恢复演练需另行核对。">
            <DataTable head={<><Th>检查项</Th><Th>结果</Th><Th>操作说明</Th></>}>
              {data.checks.map(({ item, state }) => (
                <tr key={item} className="border-b border-rule hover:bg-paper-sunken/60">
                  <Td className="whitespace-nowrap">{checkLabels[item][0]}</Td>
                  <Td className="whitespace-nowrap"><Badge tone={checks[state][1]}>{checks[state][0]}</Badge></Td>
                  <Td className="min-w-60">{checkLabels[item][1]}</Td>
                </tr>
              ))}
            </DataTable>
          </Panel>}
          <section className="dd-card dd-section space-y-4">
            <h2>{view === "rollback" ? "应用回退步骤" : "应用升级步骤"}</h2>
            {view === "upgrade" && blocked && <p role="alert" className="text-sm text-critical">
              请先处理阻塞项，再安排升级。
            </p>}
            {view === "rollback" && <p className="text-sm text-warning">回退应用版本不会回滚数据库。</p>}
            <ol className="divide-y divide-rule text-sm">
              {plan(data, view === "rollback").map(([label, text], index) => (
                <li key={label} className="flex items-start gap-3 py-3">
                  <span className="reading text-primary">0{index + 1}</span>
                  <div><strong>{label}</strong><p className="mt-1 text-ink-muted">{text}</p></div>
                </li>
              ))}
            </ol>
            <p className="text-sm text-ink-muted">维护机操作命令和恢复边界见《版本管理与启动台》运维说明。</p>
          </section>
        </>
      )}
    </div>
  );
}
