"use client";
import { QuietState } from "./Workspace";

import { useState } from "react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/primitives";
import { card, detail, field, get, link, stamp, type Page } from "@/lib/fleet";
import { componentName } from "@/lib/vocabulary";

const modes = {
  replay: "回放记录",
  archive: "历史归档或补传",
  recovered: "已恢复",
  stale: "缺少近期采样",
  live: "近期仍在触发",
};
const signals: Record<string, [string, string]> = {
  temperature: ["温度", "°C"], current: ["电流", "A"], torque: ["扭矩", "N·m"],
};
type Source = "simulation" | "live";
type Clue = {
  component: string; signal: string; mode: keyof typeof modes; warning_id: string;
  repeats: number; start: number; peak: number | null; limit: number | null;
  combined: boolean; level: string; count: number | null;
};
type Risk = {
  device_id: string; name: string; serial: string; total: number; urgent: number;
  live: number; live_urgent: number; replay: number; repeats: number;
  repeated_groups: number; clues: Clue[];
};
type Result = Page<Risk> & { source: Source; truncated: boolean };

function Evidence({ id, clue }: { id: string; clue: Clue }) {
  const [name, unit] = signals[clue.signal] ?? [clue.signal, ""];
  return (
    <li className="space-y-1 text-xs">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <strong>{componentName(clue.component)} · {name}</strong>
        <span>{modes[clue.mode]} · {clue.level === "urgent" ? "优先复核" : "需关注"}</span>
        {!!clue.repeats && <span>同指标复发 {clue.repeats} 次</span>}
        {clue.combined && <span>伴随其他指标预警</span>}
      </div>
      <div className="flex flex-wrap gap-x-3 gap-y-1 text-ink-muted">
        <span>最近触发段起点 {stamp(clue.start)}</span>
        <span>峰值 {clue.peak ?? "—"} / 当时阈值 {clue.limit ?? "—"} {unit}</span>
        <Link className={link} href={{
          pathname: detail(id), query: { at: clue.start, component: clue.component },
        }}>回放前后各 30 秒 →</Link>
      </div>
    </li>
  );
}

export function FleetRisk({ source, focus }: { source: Source; focus: (id: string) => void }) {
  const [days, range] = useState(7);
  const [offset, move] = useState(0);
  const env = source === "simulation" ? "仿真" : "真机";
  const query = useQuery({
    queryKey: ["fleet", "risks", source, days, offset],
    queryFn: () => get<Result>("/monitor/risks", { source, days, limit: 10, offset }),
    retry: false, refetchInterval: 30000,
  });
  const data = query.data?.source === source ? query.data : undefined;
  return (
    <section className={card}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-base font-semibold">{env}设备风险排行</h2>
        <select aria-label={env + "预警统计范围"} className={field + " max-w-48"} value={days}
          onChange={e => { range(Number(e.target.value)); move(0); }}>
          {[1, 7, 30, 90].map(n => <option key={n} value={n}>最近 {n} 天有更新</option>)}
        </select>
      </div>
      <details className="text-xs text-ink-muted">
        <summary className="cursor-pointer">查看排序规则与预警范围</summary>
        <p className="mt-2">
          优先显示近期仍在触发的紧急预警，再按持续预警、复发次数和紧急记录数排序。
          同部件同指标恢复后再次触发才计复发。回放按写入或更新时间纳入，单独标明。
        </p>
      </details>
      {!!data?.items.length && (
        <p className="text-xs text-ink-muted">预警仅作为复核线索，不能确认故障原因。</p>
      )}
      {query.isLoading && <p>正在汇总预警…</p>}
      {query.error && <p role="alert">{query.error.message}</p>}
      {data?.truncated && <p role="status">仅统计最近更新的 10,000 条记录，排行和复发次数可能不完整。</p>}
      {data?.total === 0 && <QuietState icon="monitor">此时间范围内没有预警记录。</QuietState>}
      {data?.items.map((r, i) => (
        <article key={r.device_id} className="space-y-2 border-t border-rule pt-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <Link className={link + " break-all"} href={detail(r.device_id)}>
              {offset + i + 1}. {r.name || r.serial}{r.name && " · " + r.serial} →
            </Link>
            <Button size="sm" onClick={() => focus(r.device_id)}>筛选预警</Button>
          </div>
          <p className="flex flex-wrap gap-x-4 gap-y-1 tabular-nums">
            <span className={r.live_urgent ? "font-semibold text-red-600" : ""}>
              实时持续 {r.live} · 其中紧急 {r.live_urgent}
            </span>
            <span>恢复后再触发 {r.repeats} 次 · 涉及 {r.repeated_groups} 组</span>
            <span>记录 {r.total} 条 · 回放 {r.replay} 条 · 紧急 {r.urgent} 条</span>
          </p>
          <ul className="space-y-2">{r.clues.map(c =>
            <Evidence key={c.warning_id} id={r.device_id} clue={c} />)}</ul>
        </article>
      ))}
      {data && (data.total > 10 || offset > 0) && (
        <div className="flex items-center gap-3 text-xs">
          <Button disabled={!offset} size="sm" onClick={() => move(offset - 10)}>上一页</Button>
          <span>有预警设备 {data.total} 台 · 第 {offset / 10 + 1} 页</span>
          <Button disabled={offset + 10 >= data.total} size="sm" onClick={() => move(offset + 10)}>下一页</Button>
        </div>
      )}
    </section>
  );
}
