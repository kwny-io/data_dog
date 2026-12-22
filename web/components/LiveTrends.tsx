"use client";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Button } from "./ui/primitives";
import { card, field, get, link, stamp, type Device } from "@/lib/fleet";

const intervals = { minute: 60, hour: 3600, day: 86400 };
const names = {
  temperature: ["温度", "°C"],
  current: ["电流绝对值", "A"],
  torque: ["扭矩绝对值", "N·m"],
} as const;

type Period = keyof typeof intervals;
type Signal = keyof typeof names;
type Point = {
  at: number;
  samples: number;
  crossings: number;
} & Record<Signal, number | null>;
type Trends = { start?: number; end?: number; items: Point[] };

export function LiveTrends({
  device,
  follow,
  onReplay,
}: {
  device: Device;
  follow: boolean;
  onReplay: (start: number, end: number) => void;
}) {
  const [period, choose] = useState<Period>("minute");
  const [signal, select] = useState<Signal>("temperature");
  const [at, inspect] = useState<number>();
  const [end, until] = useState<number>();
  const duration = intervals[period];
  const trend = useQuery({
    queryKey: ["fleet", "trends", device.id, period, end],
    queryFn: () => get<Trends>("/devices/" + encodeURIComponent(device.id) + "/trends", {
      period, end, limit: 60,
    }),
    refetchInterval: follow && end == null ? 30000 : false,
    retry: false,
  });

  const rows = trend.data?.items ?? [];
  const start = trend.data?.start;
  const stop = trend.data?.end;
  const current = rows.find((r) => at === r.at) ?? rows.at(-1);
  const [, unit] = names[signal];
  const limit = device[signal];
  const values = rows.map((r) => r[signal]).filter((v): v is number => v != null);
  const low = Math.min(0, ...values);
  const high = Math.max(1, ...values, limit ?? 0);
  const height = (value: number) => 100 * (value - low) / (high - low);
  const display = (v: number | null) => v == null ? "未采集" : v.toFixed(2) + " " + unit;
  const slots = new Map(rows.map((r) => [r.at, r]));
  const buckets = start == null ? [] : Array.from({ length: 60 }, (_, i) =>
    slots.get(start + i * duration),
  );

  function move(boundary?: number) {
    inspect(undefined);
    until(boundary);
  }

  return (
    <section className={card}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="font-semibold">历史峰值趋势</h2>
        <div className="flex flex-wrap items-center gap-2">
          <select
            aria-label="趋势指标"
            className={field + " max-w-44"}
            value={signal}
            onChange={(e) => select(e.target.value as Signal)}
          >
            {Object.entries(names).map(([key, [label]]) =>
              <option key={key} value={key}>{label}</option>,
            )}
          </select>
          <select
            aria-label="趋势粒度"
            className={field + " max-w-32"}
            value={period}
            onChange={(e) => {
              choose(e.target.value as Period);
              move();
            }}
          >
            <option value="minute">按分钟</option>
            <option value="hour">按小时</option>
            <option value="day">按天</option>
          </select>
        </div>
      </div>
      <p className="text-ink-muted text-xs">
        跨关节取每时段最大值，含回放与补传。按 UTC 划分时段，标签为本地时间。空白表示缺少读数。
        {limit != null ? "虚线为当前阈值 " + limit + " " + unit + "。" : "该指标尚未设置阈值。"}
      </p>
      {trend.error && <p role="alert">{trend.error.message} <button className={link} onClick={() => void trend.refetch()}>重试</button></p>}
      {trend.isLoading && <p>正在加载峰值…</p>}
      {trend.data && !rows.length && <p>此时段暂无聚合记录。</p>}
      {start != null && stop != null && (
        <>
          {!!values.length && (
            <div className="relative flex h-36 items-end gap-px border-b border-rule">
              {buckets.map((row, i) => {
                const value = row?.[signal];
                if (!row || value == null) return <span key={i} className="flex-1" />;
                const active = row.at === current?.at;
                const label = stamp(row.at) + " · " + display(value);
                return (
                  <button
                    type="button"
                    key={i}
                    title={label}
                    aria-label={label}
                    aria-pressed={active}
                    className={"relative h-full min-w-0 flex-1 " + (active ? "bg-teal-500/15" : "hover:bg-teal-500/10")}
                    onClick={() => inspect(row.at)}
                  >
                    <span
                      className={"absolute inset-x-0 bottom-0 min-h-px rounded-t-sm " +
                        (limit != null && value >= limit ? "bg-red-500" : "bg-teal-600") +
                        (active ? "" : " opacity-60")}
                      style={{ height: height(value) + "%" }}
                    />
                  </button>
                );
              })}
              {limit != null && (
                <span
                  className="pointer-events-none absolute inset-x-0 border-t border-dashed border-red-500"
                  style={{ bottom: height(limit) + "%" }}
                />
              )}
            </div>
          )}
          <div className="flex flex-wrap justify-between gap-2 text-xs tabular-nums text-ink-muted">
            <span>{stamp(start)}</span>
            <span>{stamp(stop - 1)}</span>
          </div>
          {current && (
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <p>{stamp(current.at)} 起 · 峰值 <strong>{display(current[signal])}</strong></p>
                <p>本时段 {current.samples} 条样本 · 任一指标越线 {current.crossings} 条</p>
              </div>
              <button className={link} onClick={() => onReplay(current.at, current.at + duration)}>
                回放该时段 →
              </button>
            </div>
          )}
          <div className="flex flex-wrap gap-2">
            <Button size="sm" onClick={() => move(start - 1)}>更早时段</Button>
            {end != null && <Button size="sm" onClick={() => move()}>返回最新</Button>}
          </div>
        </>
      )}
    </section>
  );
}
