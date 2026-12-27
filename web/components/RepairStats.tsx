"use client";

import { useQuery } from "@tanstack/react-query";
import { card, get } from "@/lib/fleet";

type Source = "simulation" | "live";
type Stats = {
  source: Source;
  closed: number;
  priced: number;
  total_fen: number | null;
  failures: number;
  timed: number;
  intervals: number;
  mttr_minutes: number | null;
  mtbf_hours: number | null;
};

export function RepairStats({ source }: { source: Source }) {
  const query = useQuery({
    queryKey: ["fleet", "maintenance", "stats", source],
    queryFn: () => get<Stats>("/maintenance/stats", { source }),
    refetchInterval: 60_000,
  });
  if (query.isError) return <p role="alert">维修统计读取失败 · {query.error.message}</p>;
  const stats = query.data;
  if (!stats || stats.source !== source) return <p>正在读取维修统计…</p>;
  const amount = stats.total_fen == null ? "—" : "¥" + (stats.total_fen / 100).toFixed(2);
  const values = [
    ["已记录维修费", amount, stats.priced + " 张工单有费用"],
    ["平均修复时间 MTTR", stats.mttr_minutes == null ? "—" :
      stats.mttr_minutes.toFixed(2) + " 分钟", stats.timed + " 条有效用时"],
    ["平均故障间隔 MTBF", stats.mtbf_hours == null ? "—" :
      stats.mtbf_hours.toFixed(2) + " 小时", stats.intervals + " 条有效间隔"],
  ] as const;
  return (
    <section className={card}>
      <h2 className="font-semibold">
        {source === "simulation" ? "仿真" : "真机"}维修统计 · 已复检关闭 {stats.closed} 单
      </h2>
      <div className="dd-stats-group my-3 grid gap-3 sm:grid-cols-3">
        {values.map(([label, value, note]) => (
          <div key={label}>
            <p className="text-sm">{label}</p>
            <strong className="text-xl tabular-nums">{value}</strong>
            <p className="text-xs text-ink-muted">{note}</p>
          </div>
        ))}
      </div>
      <p className="text-xs text-ink-muted">
        汇总当前来源下所有已登记设备。{stats.failures} 单记录实际失效或故障间隔。
        MTTR 仅统计其中有维修用时的工单，MTBF 仅统计明确填写的运行间隔。缺测记为「—」。
      </p>
    </section>
  );
}
