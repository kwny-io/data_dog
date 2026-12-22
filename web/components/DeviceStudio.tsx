"use client";

import { useEffect, useMemo, useState } from "react";
import { Panel, Button } from "./ui/primitives";
import { SourceWizard } from "./SourceWizard";
import { Go2Twin } from "./Go2Twin";
import { assess, byPart, minute, type Sample } from "@/lib/telemetry-replay";
import { componentName } from "@/lib/vocabulary";
import { duration } from "@/lib/run-stats";

const stamp = (t: number) => new Date(t).toLocaleString("zh-CN", { hour12: false });
const frameStamp = (t: number) => stamp(t) + "." + String(new Date(t).getMilliseconds()).padStart(3, "0");
const small = "text-xs text-ink-muted";
const field = "ml-2 rounded border border-rule bg-panel px-2 py-1 text-ink";
function Line({ rows, limit }: { rows: Sample[]; limit: number }) {
  const top = Math.max(limit, ...rows.map((p) => p.value)) + 3;
  const low = Math.min(limit, ...rows.map((p) => p.value)) - 3;
  const first = rows[0]!.time;
  const elapsed = Math.max(1, rows.at(-1)!.time - first);
  const y = (v: number) => 112 - ((v - low) / (top - low)) * 102;
  const points = rows
    .map((p) => ((p.time - first) * 474) / elapsed + 3 + "," + y(p.value))
    .join(" ");
  return (
    <figure className="bg-panel/60 mt-3 rounded-lg p-3">
      <figcaption className={small}>
        温度序列 · 虚线为 {limit} °C 阈值 · 最近 {rows.length} 点
      </figcaption>
      <svg viewBox="0 0 480 122" className="w-full" aria-label="部件温度趋势">
        {[15, 58, 100].map((v) => (
          <path key={v} d={"M0 " + v + "H480"} stroke="currentColor" opacity=".12" />
        ))}
        <line
          x1="0"
          x2="480"
          y1={y(limit)}
          y2={y(limit)}
          stroke="#e4605a"
          strokeDasharray="5 4"
        />
        <polyline points={points} fill="none" stroke="#159f9a" strokeWidth="2.4" />
        <circle
          cx={rows.length > 1 ? 477 : 3}
          cy={y(rows.at(-1)!.value)}
          r="3"
          fill="#159f9a"
        />
      </svg>
      <div className={"flex justify-between " + small}>
        <span>{stamp(first)}</span>
        <span>{stamp(rows.at(-1)!.time)}</span>
      </div>
    </figure>
  );
}

function LifeReview({ part, now }: { part: string; now: number }) {
  const [prediction, setPrediction] = useState("");
  const [actual, setActual] = useState("");
  const hours = (Date.parse(actual) - now) / 3600000;
  return (
    <details className="border-rule rounded-lg border p-3">
      <summary className="cursor-pointer">剩余寿命验证 · {componentName(part)}</summary>
      <p className={"my-2 " + small}>
        基准采样 {stamp(now)}
        。填入该时刻外部模型给出的寿命预测，以及之后的实际失效时间。仅做单次误差核对，升温越线不能代替真实失效。
      </p>
      <div className="flex flex-wrap gap-3">
        <label>
          预测小时
          <input
            className={field + " w-24"}
            type="number"
            min="0"
            value={prediction}
            onChange={(e) => setPrediction(e.target.value)}
          />
        </label>
        <label>
          失效时间
          <input
            className={field}
            type="datetime-local"
            value={actual}
            onChange={(e) => setActual(e.target.value)}
          />
        </label>
      </div>
      <p className="mt-2">
        {prediction && actual
          ? hours > 0 && Number(prediction) >= 0
            ? `实际剩余 ${hours.toFixed(2)} 小时 · 绝对误差 ${Math.abs(Number(prediction) - hours).toFixed(2)} 小时`
            : "检查预测值与时间顺序"
          : "等待预测值与失效记录"}
      </p>
    </details>
  );
}

function nearest(times: number[], target?: number) {
  if (target == null || !times.length) return null;
  return times.reduce((best, t, i) =>
    Math.abs(t - target) < Math.abs(times[best]! - target) ? i : best, 0);
}

export function DeviceStudio({
  archive,
  suspended = false,
}: {
  suspended?: boolean;
  archive?: {
    live?: boolean;
    smooth?: boolean;
    focus?: number;
    rows: Sample[];
    label: string;
    temperature: number;
    current?: number | null;
    torque?: number | null;
  };
} = {}) {
  const [label, setSource] = useState("");
  const [local, setSamples] = useState<Sample[]>([]);
  const source = archive?.label ?? label,
    samples = archive?.rows ?? local;
  const [playing, play] = useState(false);
  const [speed, setSpeed] = useState(0);
  const [part, setPart] = useState("");
  const [threshold, setThreshold] = useState(archive?.temperature ?? 95);
  const [mins, setMins] = useState(10);
  const ticks = useMemo(
    () => Array.from(new Set(samples.map((s) => s.time))),
    [samples],
  );
  const [frame, setFrame] = useState<number | null>(() => nearest(ticks, archive?.focus));
  const index = frame == null ? ticks.length - 1 : Math.min(frame, ticks.length - 1);
  const current = ticks[index] ?? 0;
  const step = (ticks[index + 1] ?? current) - current;
  const live = archive?.live ?? false;
  function seek(i: number | null) {
    play(false);
    setFrame(i);
  }
  const groups = useMemo(
    () =>
      byPart(samples.filter((r) => r.time <= current))
        .filter((g) => !live || current - g.rows.at(-1)!.time <= 5000)
        .map((g) => ({
          ...g,
          ...assess(g.rows, threshold, mins * minute),
        }))
        .sort((a, b) => a.score - b.score),
    [samples, current, threshold, mins, live],
  );
  const selected = groups.find((g) => g.part === part) ?? groups[0];
  const points = useMemo(() => groups.map((g) => g.last), [groups]);
  useEffect(() => {
    if (!playing) return;
    if (suspended || live || index >= ticks.length - 1) {
      play(false);
      return;
    }
    // Batched logs may contain long pauses. Preserve their timing at the selected
    // speed and split waits longer than the browser's signed timer maximum.
    let timer: number;
    const deadline = performance.now() + (speed ? step / speed : 150);
    function advance() {
      const left = deadline - performance.now();
      if (left <= 0) setFrame(index + 1);
      else timer = window.setTimeout(advance, Math.min(left, 2147483647));
    }
    advance();
    return () => window.clearTimeout(timer);
  }, [index, playing, live, speed, step, suspended, ticks.length]);
  const risk = groups.filter((g) => g.last.value >= threshold || g.eta !== null);
  return (
    <Panel title="设备工作台" subtitle={live
      ? "跟随最新采样 · 轨迹显示最近 1,200 条记录，阈值试算只作用于此视图"
      : "数据源 → 样本预览 → 采集或回放 → 部件分析"}>
      <div className="space-y-4 p-4 text-sm">
        {!archive && (
          <SourceWizard
            onRows={(rows, label) => {
              setSamples(rows);
              setSource(label);
              if (!rows.length) {
                seek(null);
                setPart("");
              }
            }}
          />
        )}
        {selected && (
          <>
            <div className="border-rule flex flex-wrap items-center justify-between gap-3 border-t pt-4">
              <strong className="break-all">{source}</strong>
              <label>
                温度阈值
                <select
                  value={threshold}
                  className={field}
                  onChange={(e) => setThreshold(+e.target.value)}
                >
                  {Array.from(new Set([70, 75, 80, 85, 90, 95, 100, 105, archive?.temperature ?? 95]))
                    .sort((a, b) => a - b)
                    .map((v) => (
                      <option value={v} key={v}>
                        {v} °C
                      </option>
                    ))}
                </select>
              </label>
              <label>
                预警提前范围
                <select
                  value={mins}
                  className={field}
                  onChange={(e) => setMins(+e.target.value)}
                >
                  {[1, 5, 10, 15, 30, 60, 120].map((v) => (
                    <option value={v} key={v}>
                      {v} 分钟
                    </option>
                  ))}
                </select>
              </label>
            </div>
            {live ? (
              <p className="tabular-nums">最新采样 · {frameStamp(current)} · 模型隐藏比最新帧落后 5 秒以上的关节读数</p>
            ) : (
              <div className="space-y-2">
                <div className="flex flex-wrap items-center gap-3">
                  <span className="tabular-nums">{frameStamp(current)}</span>
                  <input
                    className="min-w-28 flex-1 accent-teal-500"
                    type="range"
                    aria-label="回放时间"
                    min={0}
                    max={ticks.length - 1}
                    value={index}
                    onChange={(e) => seek(+e.target.value)}
                  />
                  <span className="tabular-nums">{index + 1} / {ticks.length} 帧</span>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <Button size="sm" disabled={index <= 0} onClick={() => seek(index - 1)}>上一帧</Button>
                  <Button
                    size="sm"
                    disabled={ticks.length < 2}
                    onClick={() => {
                      if (!playing && index === ticks.length - 1) setFrame(0);
                      play(!playing);
                    }}
                  >
                    {playing ? "暂停" : "播放"}
                  </Button>
                  <Button size="sm" disabled={index >= ticks.length - 1} onClick={() => seek(index + 1)}>下一帧</Button>
                  <Button size="sm" onClick={() => seek(null)}>最新采样</Button>
                  <select className={field} aria-label="回放速度" value={speed} onChange={(e) => setSpeed(+e.target.value)}>
                    <option value={0}>快速浏览 · 每帧 150 ms</option>
                    <option value={1}>原始时间 · 1×</option>
                    {[0.5, 2, 4, 10, 60, 300].map((s) => <option key={s} value={s}>原始时间 · {s}×</option>)}
                  </select>
                  {speed > 0 && step > 0 && <span className={small}>下一帧间隔 {(step / speed / 1000).toFixed(3)} 秒</span>}
                </div>
              </div>
            )}
            <p className={small}>
              {groups.length} 个部件 · {risk.length} 个需关注 · {samples.length} 条样本
              · 颜色随各部件末次采样变化
            </p>
            <div className="grid gap-4 lg:grid-cols-2">
              <Go2Twin
                selected={selected.part}
                points={points}
                smooth={!!archive?.smooth}
                limit={threshold}
                current={archive?.current}
                torque={archive?.torque}
                onSelect={setPart}
              />
              <div className="min-w-0">
                <select
                  aria-label="选择部件"
                  className="border-rule bg-panel text-ink mb-3 w-full truncate rounded border p-2"
                  value={selected.part}
                  onChange={(e) => setPart(e.target.value)}
                >
                  {groups.map((g) => (
                    <option key={g.part} value={g.part}>
                      {componentName(g.part)} · {g.last.value} °C
                    </option>
                  ))}
                </select>
                <div className="grid grid-cols-3 gap-2">
                  <div>
                    当前温度
                    <p className="mt-1 text-lg font-semibold">
                      {selected.last.value} °C
                    </p>
                  </div>
                  <div>
                    热健康分
                    <p className="mt-1 text-lg font-semibold">{selected.score} / 100</p>
                  </div>
                  <div>
                    阈值余量
                    <p className="mt-1 text-lg font-semibold">
                      {(threshold - selected.last.value).toFixed(1)} °C
                    </p>
                  </div>
                </div>
                <Line rows={selected.rows.slice(-120)} limit={threshold} />
                <p className="mt-3 font-medium">
                  {selected.last.value >= threshold
                    ? "已越线 · 建议优先复核该部件的温度与负载记录"
                    : selected.eta !== null
                      ? "预计 " +
                        duration(selected.eta) +
                        " 后越线 · 建议安排检查散热和负载"
                      : selected.rows.length < 6
                        ? "采样不足 · 至少需要 6 个采样点"
                        : "尚无可靠越线时间 · 持续观察"}
                </p>
                <p className={"mt-2 " + small}>
                  仅作局部试算。每低于阈值 1 °C 得 5 分，最高 100 分。预计越线扣 15
                  分。此分数只反映温度。
                </p>
              </div>
            </div>
            <div className="grid gap-4 lg:grid-cols-2">
              <div className="border-rule space-y-2 rounded-lg border p-4">
                <h3 className="font-semibold">
                  {live ? "当前窗口试算" : "预警回放评估"} · {componentName(selected.part)}
                </h3>
                <div className="grid grid-cols-4 gap-2 py-2">
                  {[
                    ["命中", selected.hits],
                    ["误报", selected.falseAlarms],
                    ["漏报", selected.missed],
                    ["待观察", Number(selected.pending)],
                  ].map(([label, n]) => (
                    <div key={label}>
                      <span className={small}>{label}</span>
                      <p className="text-xl font-medium">{n}</p>
                    </div>
                  ))}
                </div>
                <p>
                  提前量中位数 {duration(selected.medianLead)} · ETA 平均误差{" "}
                  {selected.meanError === 0 ? "0 秒" : duration(selected.meanError)}
                </p>
                <p className={small}>
                  仅用当时已到达的 6–12
                  个采样点拟合趋势。每次首次预警匹配一次越线，观察期未满的记录单列。数据断档会影响结果。
                </p>
              </div>
              <div className="border-rule rounded-lg border p-4">
                <h3 className="font-semibold">故障时间轴与证据</h3>
                <p className={"my-2 break-all " + small}>
                  末次事件 {selected.last.id} · 固件 {selected.last.firmware}
                </p>
                <ol className="max-h-48 space-y-2 overflow-y-auto">
                  {selected.timeline
                    .slice()
                    .reverse()
                    .map((v, i) => (
                      <li key={i} className="border-primary border-l-2 pl-3">
                        {v.label} · {v.value} °C<p className={small}>{stamp(v.time)}</p>
                      </li>
                    ))}
                </ol>
                {!selected.timeline.length && (
                  <p className={small}>当前时间点之前暂无预警或越线。</p>
                )}
              </div>
            </div>
            {!live && <LifeReview
              key={selected.part + selected.last.id}
              part={selected.part}
              now={selected.last.time}
            />}
          </>
        )}
      </div>
    </Panel>
  );
}
