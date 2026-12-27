"use client";

import Link from "next/link";
import { useState } from "react";
import {
  Area,
  AreaChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { useRuns, useSummary } from "@/lib/api/queries";
import type { AlertState, InvestigationRun, Summary } from "@/lib/api/types";
import { ALERT_STATE_ORDER, ALERT_STATE_LABEL, isActiveAlert } from "@/lib/domain";
import { ReferencePose } from "./ReferencePose";
import { StatGrid, type Stat } from "./Workspace";
import { duration, runStats } from "@/lib/run-stats";
import { ConsoleIcon } from "./ConsoleIcon";
import { FleetSummary } from "./FleetSummary";

const hues: Record<AlertState, string> = {
  detected: "#f0ad3b",
  confirmed: "#fb695f",
  escalated: "#bc365b",
  recovering: "#4379f5",
  resolved: "#19ab94",
  closed: "#8d9eb9",
  suppressed: "#9d82d1",
  rejected: "#77808e",
};

function AlertRing({ counts }: { counts?: Summary["alerts_by_state"] }) {
  const total = ALERT_STATE_ORDER.reduce((n, state) => n + (counts?.[state] ?? 0), 0);
  const states = ALERT_STATE_ORDER.filter((s) => counts?.[s]);
  let end = 0;
  const stops = states.map((s) => {
    const start = end;
    end += (counts![s]! / total) * 100;
    return hues[s] + " " + start + "% " + end + "%";
  });
  return (
    <section className="dd-card dd-alerts">
      <div className="dd-row">
        <h2>告警分布</h2>
        <Link href="/alerts">
          全部告警 <ConsoleIcon name="next" size={15} />
        </Link>
      </div>
      <div className="dd-pie">
        <div
          className="dd-ring"
          style={{
            background: total
              ? "conic-gradient(" + stops.join(",") + ")"
              : "var(--rule)",
          }}
        >
          <div>
            <strong>{counts ? total : "—"}</strong>
            <span>告警总数</span>
          </div>
        </div>
        <ul>
          {states.map((s) => (
            <li key={s}>
              <i style={{ background: hues[s] }} />
              {ALERT_STATE_LABEL[s]}
              <b>{counts?.[s]}</b>
            </li>
          ))}
          {!total && <li>{counts ? "暂无告警" : "等待统计"}</li>}
        </ul>
      </div>
    </section>
  );
}

function Activity({
  rows,
  pending,
  failed,
}: {
  rows: InvestigationRun[];
  pending: boolean;
  failed: boolean;
}) {
  const [tokens, setTokens] = useState(false);
  const samples = rows
    .filter((row) => row.status === "succeeded")
    .sort((a, b) => b.created_at - a.created_at)
    .slice(0, 30)
    .reverse();
  const data = samples.map((r, i) => ({
    index: i + 1,
    time: new Date(r.created_at * 1000).toLocaleString("zh-CN", { hour12: false }),
    value: tokens
      ? r.usage.total_tokens || null
      : r.duration_ms > 0
        ? r.duration_ms / 60000
        : null,
  }));
  const unit = tokens ? "Token" : "分钟";
  return (
    <section className="dd-card dd-activity">
      <div className="dd-row">
        <h2>调查趋势</h2>
        <div className="dd-segment">
          <button type="button" aria-pressed={!tokens} onClick={() => setTokens(false)}>
            耗时
          </button>
          <button type="button" aria-pressed={tokens} onClick={() => setTokens(true)}>
            Token
          </button>
        </div>
      </div>
      <p>
        {samples.length
          ? "最近 " + samples.length + " 次成功调查 · 按时间排序 · 单位为" + unit
          : ""}
      </p>
      {data.some((d) => d.value != null) ? (
        <div
          className="dd-plot"
          role="img"
          aria-label={"按时间顺序展示调查" + (tokens ? "Token 用量" : "耗时")}
        >
          <ResponsiveContainer width="100%" height="100%">
            <AreaChart data={data} margin={{ top: 12, right: 12, bottom: 0, left: 0 }}>
              <defs>
                <linearGradient id="activityInk" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor="var(--accent-hi)" stopOpacity=".34" />
                  <stop offset="100%" stopColor="var(--accent-hi)" stopOpacity=".015" />
                </linearGradient>
              </defs>
              <CartesianGrid
                stroke="var(--rule)"
                strokeDasharray="4 4"
                vertical={false}
              />
              <XAxis
                dataKey="index"
                axisLine={false}
                tickLine={false}
                minTickGap={22}
                tick={{ fontSize: 12, fill: "var(--ink-faint)" }}
              />
              <YAxis
                axisLine={false}
                tickLine={false}
                width={42}
                tick={{ fontSize: 12, fill: "var(--ink-faint)" }}
                tickFormatter={(v: number) => (v >= 1000 ? v / 1000 + "k" : String(v))}
              />
              <Tooltip
                labelFormatter={(_, payload) => payload[0]?.payload.time}
                formatter={(v: number) => [
                  v.toLocaleString("zh-CN", { maximumFractionDigits: 2 }) + " " + unit,
                  tokens ? "用量" : "耗时",
                ]}
                contentStyle={{
                  borderRadius: 10,
                  background: "var(--panel)",
                  borderColor: "var(--rule)",
                  fontSize: 13,
                }}
              />
              <Area
                type="monotone"
                dataKey="value"
                stroke="var(--accent-hi)"
                strokeWidth={2.4}
                fill="url(#activityInk)"
                dot={{ r: 2, fill: "var(--panel)" }}
                isAnimationActive={false}
              />
            </AreaChart>
          </ResponsiveContainer>
        </div>
      ) : (
        <div className="dd-plot text-ink-muted grid place-items-center text-sm">
          {pending
            ? "正在读取调查记录…"
            : failed
              ? "调查记录暂不可用"
              : "暂无可展示的记录"}
        </div>
      )}
    </section>
  );
}

export function Dashboard({
  openStudio,
  openCosts,
}: {
  openStudio: () => void;
  openCosts: () => void;
}) {
  const summary = useSummary();
  const runs = useRuns();
  const counts = summary.data?.alerts_by_state;
  const active =
    counts &&
    ALERT_STATE_ORDER.filter(isActiveAlert).reduce((n, s) => n + (counts[s] ?? 0), 0);
  const rows = runs.data?.items ?? [];
  const stats = runStats(rows, "", "");
  const [median, unit] = duration(stats.median).split(" ");
  const cards: Stat[] = [
    ["stack", "候选事件", summary.data?.candidates_total, "查看候选", "/investigate"],
    [
      "alert",
      "活动告警",
      active,
      counts ? (counts.detected ?? 0) + " 条待复核" : "等待统计",
      "/alerts",
    ],
    [
      "check",
      "成功调查",
      runs.data && stats.count,
      runs.data ? "最近 " + rows.length + " 条记录" : "等待统计",
      openCosts,
    ],
    [
      "time",
      "调查耗时中位数",
      <>
        {median}
        {unit && <span className="dd-stat-unit"> {unit}</span>}
      </>,
      runs.data ? stats.timed + " 条耗时记录" : "等待统计",
      openCosts,
    ],
  ];
  return (
    <div className="dd-overview">
      {(summary.isError || runs.isError) && (
        <p className="text-warning text-sm" role="alert">
          部分统计读取失败，请检查后端连接后刷新。
        </p>
      )}
      <StatGrid cards={cards} />
      <div className="dd-split">
        <section className="dd-feature">
          <ReferencePose />
          <div className="dd-feature-copy">
            <div className="dd-model">
              <ConsoleIcon name="device" size={16} /> UNITREE GO2
            </div>
            <h2>设备工作台</h2>
            <p>回放遥测日志，定位异常关节</p>
            <button type="button" onClick={openStudio}>
              进入工作台 <ConsoleIcon name="arrow" size={16} />
            </button>
          </div>
          <span className="dd-pose-caption">参考站姿</span>
        </section>
        <AlertRing counts={counts} />
        <Activity rows={rows} pending={runs.isPending} failed={runs.isError} />
        <FleetSummary />
      </div>
    </div>
  );
}
