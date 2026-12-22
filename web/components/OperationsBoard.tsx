"use client";

import { useState } from "react";
import { Button, Panel, SkeletonRows } from "@/components/ui/primitives";
import { useForecasts, useRuns } from "@/lib/api/queries";
import type { ForecastOverview, InvestigationRun } from "@/lib/api/types";
import { componentName } from "@/lib/vocabulary";
import { duration, runStats } from "@/lib/run-stats";
import { useTenant } from "@/lib/providers";
import { CostBreakdown, PricingDemo, costs, dollars, logPrice, modelName, usePrices } from "./InvestigationPricing";

const date = (seconds: number) =>
  new Date(seconds * 1000).toLocaleString("zh-CN", { hour12: false });
const status = { succeeded: "完成", failed: "失败", cancelled: "取消" };
const cell = "px-4 py-3 text-left whitespace-nowrap";
const muted = "text-xs text-ink-muted";

function Stat({ label, value, note }: { label: string; value: string; note: string }) {
  return (
    <div className="border-rule bg-panel/50 min-w-0 rounded-lg border p-4">
      <div className={muted}>{label}</div>
      <div className="reading text-ink my-2 text-xl font-semibold">{value}</div>
      <div className={muted}>{note}</div>
    </div>
  );
}

export function InvestigationBoard() {
  const query = useRuns();
  const { tenant } = useTenant();
  return (
    <RunPanel
      tenant={tenant}
      rows={query.data?.items ?? []}
      pending={query.isPending}
      error={query.isError}
      actions={
        <Button size="sm" onClick={() => query.refetch()} disabled={query.isFetching}>
          刷新
        </Button>
      }
    />
  );
}

type RunProps = {
  tenant?: string;
  rows: InvestigationRun[];
  pending?: boolean;
  error?: boolean;
  actions?: React.ReactNode;
};

export function RunPanel(props: RunProps) {
  return <TenantRuns key={props.tenant} {...props} />;
}

function TenantRuns({ rows, pending, error, actions, tenant = "" }: RunProps) {
  const { editor, estimate, hasTrial } = usePrices(tenant, rows);
  const [page, setPage] = useState(0);
  const stats = runStats(rows, "", "");
  const trial = costs(rows, estimate);
  const offset = Math.min(page, Math.max(0, Math.ceil(rows.length / 5) - 1)) * 5;
  return (
    <Panel
      title="调查耗时与费用"
      subtitle="最近 200 条运行记录 · 只统计成功调查 · 重复同步调查保留最新记录"
      actions={actions}
    >
      {pending ? (
        <SkeletonRows rows={3} />
      ) : error ? (
        <p role="alert" className="text-warning p-5">
          运行日志读取失败，请检查服务和租户设置。
        </p>
      ) : !rows.length ? (
        <p className="text-ink-muted p-5 text-sm">
          暂无调查日志。在调查台完成一次仿真调查后，耗时会显示在这里。
        </p>
      ) : (
        <div className="space-y-4 p-4">
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
            <Stat
              label="成功调查"
              value={String(stats.count)}
              note={`共 ${rows.length} 条运行记录`}
            />
            <Stat
              label="单次耗时中位数"
              value={duration(stats.median)}
              note={`P95  ${duration(stats.p95)} · ${stats.timed} 条有耗时`}
            />
            <Stat
              label="模型调用耗时中位数"
              value={duration(stats.modelMedian)}
              note={`${stats.modelCount} 条有模型耗时`}
            />
            <Stat
              label="平均 Token 用量"
              value={
                stats.meanTokens == null
                  ? "—"
                  : Math.round(stats.meanTokens).toLocaleString("zh-CN")
              }
              note={`${stats.metered} 条有用量`}
            />
            <Stat
              label="单次日志费用均值"
              value={dollars(stats.meanCost)}
              note={`${stats.priced} 条有日志费用 · 美元`}
            />
            <Stat
              label="单次费用试算均值"
              value={dollars(trial.mean)}
              note={hasTrial ? `${trial.priced} 条可试算 · 美元` : "请为模型填写输入和输出单价"}
            />
          </div>
          {editor}
          <CostBreakdown rows={rows} estimate={estimate} />
          <div className="overflow-x-auto">
            <table className="w-full text-sm tabular-nums">
              <thead className={muted}>
                <tr>
                  {[
                    "记录时间",
                    "候选事件",
                    "模型",
                    "状态",
                    "整次调查",
                    "模型调用",
                    "Token 总数",
                    "日志费用",
                    "本地试算",
                  ].map((t) => (
                    <th key={t} className={cell}>
                      {t}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {rows.slice(offset, offset + 5).map((r) => (
                  <tr className="border-rule border-t" key={r.run_id}>
                    <td className={cell}>{r.created_at > 0 ? date(r.created_at) : "—"}</td>
                    <td className={cell} title={r.run_id}>
                      {r.candidate_id}
                    </td>
                    <td className={cell}>{modelName(r) || "未记录模型"}</td>
                    <td className={cell}>{status[r.status]}</td>
                    <td className={cell}>
                      {r.usage.phases_ms ? (
                        <details>
                          <summary className="text-primary cursor-pointer">
                            {duration(r.duration_ms)}
                          </summary>
                          <div className="text-ink-muted my-2 space-y-1 text-xs">
                            <div>取证 {duration(r.usage.phases_ms.evidence)}</div>
                            <div>准备 {duration(r.usage.phases_ms.prepare)}</div>
                            <div>
                              调查与工具 {duration(r.usage.phases_ms.investigate)}
                            </div>
                            <div>
                              报告与告警 {duration(r.usage.phases_ms.report_and_alert)}
                            </div>
                          </div>
                        </details>
                      ) : (
                        duration(r.duration_ms)
                      )}
                    </td>
                    <td className={cell}>{duration(r.usage.duration_ms)}</td>
                    <td className={cell}>
                      {r.usage.total_tokens && r.usage.total_tokens > 0
                        ? r.usage.total_tokens.toLocaleString("zh-CN")
                        : "—"}
                      <div className={muted}>输入 {r.usage.prompt_tokens ?? "—"} · 输出 {r.usage.completion_tokens ?? "—"}</div>
                    </td>
                    <td className={cell}>{dollars(logPrice(r))}</td>
                    <td className={cell}>{dollars(estimate(r))}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className={muted}>缺少耗时、用量或单价时显示 —，不计入对应均值。日志费用仅展示有用量且明确标记为非估算的金额。</p>
            <div className="flex items-center gap-2 text-xs">
              <Button
                size="sm"
                disabled={!offset}
                onClick={() => setPage(offset / 5 - 1)}
              >
                上一页
              </Button>
              {offset + 1}–{Math.min(offset + 5, rows.length)} / {rows.length}
              <Button
                size="sm"
                disabled={offset + 5 >= rows.length}
                onClick={() => setPage(offset / 5 + 1)}
              >
                下一页
              </Button>
            </div>
          </div>
        </div>
      )}
      <PricingDemo />
    </Panel>
  );
}

export function ForecastBoard() {
  const q = useForecasts();
  return (
    <ForecastPanel
      data={q.data}
      pending={q.isPending}
      error={q.isError}
      retry={() => q.refetch()}
    />
  );
}

export function ForecastPanel({
  data,
  pending,
  error,
  retry,
}: {
  data?: ForecastOverview;
  pending?: boolean;
  error?: boolean;
  retry?: () => void;
}) {
  return (
    <Panel
      title="仿真阈值预警"
      subtitle="从末次采样推算到达阈值的时间 · 仅供回放分析，不发送通知"
    >
      {pending ? (
        <SkeletonRows rows={2} />
      ) : !data || error ? (
        <div role="alert" className="p-4 text-sm">
          无法读取预测数据。
          <Button size="sm" onClick={retry}>
            重试
          </Button>
        </div>
      ) : !data.items.length ? (
        <p className="text-ink-muted p-4 text-sm">
          暂无可计算的遥测信号。请检查仿真数据和阈值配置。
        </p>
      ) : (
        <div className="space-y-3 p-4">
          <p className={muted}>
            最近 {data.rows} 条遥测 · 每个部件最多 {data.points} 个采样点 · 至少{" "}
            {data.min_samples} 点 · 预测范围 {data.horizon_hours} 小时
          </p>
          <ul className="divide-rule max-h-80 divide-y overflow-y-auto">
            {data.items.map((f) => {
              const warn = f.status === "warning";
              const unit =
                f.signal === "temperature" ? " °C" : f.signal === "current" ? " A" : "";
              return (
                <li
                  key={JSON.stringify([f.device_sn, f.component_ref, f.signal])}
                  className="grid items-center gap-3 py-3 text-sm sm:grid-cols-3"
                >
                  <div>
                    {componentName(f.component_ref)}
                    <div className={muted}>
                      {f.device_sn} · {date(f.last_sample)}
                    </div>
                  </div>
                  <div>
                    {f.signal === "temperature" ? "温度" : f.signal}{" "}
                    {Number(f.current.toFixed(2))}
                    {unit} / {f.threshold}
                    {unit}
                    <div className="bg-paper-sunken mt-2 h-1 rounded">
                      <div
                        className={
                          f.status === "exceeded"
                            ? "bg-critical h-full"
                            : warn
                              ? "bg-warning h-full"
                              : "bg-primary h-full"
                        }
                        style={{
                          width:
                            f.threshold > 0
                              ? Math.max(
                                  0,
                                  Math.min(100, (f.current / f.threshold) * 100),
                                ) + "%"
                              : "0%",
                        }}
                      />
                    </div>
                  </div>
                  <div
                    className={
                      warn
                        ? "text-warning"
                        : f.status === "exceeded"
                          ? "text-critical"
                          : "text-ink-muted"
                    }
                  >
                    {warn && f.eta_hours != null
                      ? "预计 " + duration(f.eta_hours * 3600000) + " 后达阈值"
                      : f.status === "exceeded"
                        ? "已达阈值"
                        : f.status === "insufficient"
                          ? "样本不足"
                          : "暂无可靠到达时间"}
                    <div className={muted}>{f.n_samples} 个采样点</div>
                  </div>
                </li>
              );
            })}
          </ul>
        </div>
      )}
    </Panel>
  );
}
