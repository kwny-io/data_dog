"use client";

import Link from "next/link";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { card, detail, environment, field, get, link, stamp, type Device } from "@/lib/fleet";
import { componentName } from "@/lib/vocabulary";
import { Button } from "./ui/primitives";

const names = {
  temperature: "温度 °C",
  current: "电流绝对值 A",
  torque: "扭矩绝对值 N·m",
};
const status = {
  insufficient_target: "本机样本不足",
  insufficient_peers: "参考设备不足",
  above: "高于参考范围",
  below: "低于参考范围",
  within: "在参考范围内",
};
type Metric = keyof typeof names;
type Comparison = {
  signal: Metric;
  windows: number;
  observed: number | null;
  peer_count: number;
  reference: number | null;
  mad: number | null;
  delta: number | null;
  threshold: number | null;
  status: keyof typeof status;
};
type Peer = {
  device_id: string;
  serial: string;
  revision: number;
  windows: Record<Metric, number>;
  values: Record<Metric, number | null>;
  intervals: {
    component: string;
    label_id: string;
    revision: number;
    started: number;
    ended: number;
    samples: number;
    limited: boolean;
  }[];
};
type Snapshot = {
  axes: string[];
  conditions: string[];
  minimum_peers: number;
  minimum_windows: number;
  target_seconds: number;
  limited: boolean;
  model: string;
  archive: boolean;
  result: {
    axis: string;
    condition: string;
    components: string[];
    start: number;
    at: number;
    signals: Comparison[];
    sources: Peer[];
  } | null;
};

function display(value: number | null) {
  return value == null ? "—" : value.toLocaleString("zh-CN", { maximumFractionDigits: 2 });
}

function Signal({ data: row }: { data: Comparison }) {
  const review = row.status === "above" || row.status === "below";
  return (
    <article className="space-y-2 rounded-lg border border-rule p-3">
      <div className="flex flex-wrap justify-between gap-1">
        <strong>{names[row.signal]}</strong>
        <span className={review ? "font-medium text-amber-600" : "text-ink-muted"}>
          {status[row.status]}
        </span>
      </div>
      <div className="grid grid-cols-3 gap-2 tabular-nums">
        <div><p className="text-xs text-ink-muted">本机</p>{display(row.observed)}</div>
        <div><p className="text-xs text-ink-muted">参考中位数</p>{display(row.reference)}</div>
        <div><p className="text-xs text-ink-muted">差值</p>
          {row.delta != null && row.delta > 0 ? "+" : ""}{display(row.delta)}
        </div>
      </div>
      <p className="text-xs text-ink-muted">
        本机 {row.windows} 秒有采样 · 参考 {row.peer_count} 台
        {row.threshold != null && <><br />绝对偏差中位数 {display(row.mad)} · 参考幅度 ±{display(row.threshold)}</>}
      </p>
    </article>
  );
}

function Evidence({ peer }: { peer: Peer }) {
  return (
    <article className="space-y-2 border-t border-rule pt-3">
      <div className="flex flex-wrap gap-x-3">
        <Link href={detail(peer.device_id)} className={link}>{peer.serial}</Link>
        <span>配置 v{peer.revision} · {peer.intervals.length} 个正常区间</span>
      </div>
      <div className="flex flex-wrap gap-x-4 text-xs">
        {(Object.keys(names) as Metric[]).map(k => (
          <span key={k}>
            {names[k]} · {display(peer.values[k])}（{peer.windows[k]} 秒有采样）
          </span>
        ))}
      </div>
      {peer.intervals.map(i => (
        <p key={i.label_id} className="break-all text-xs text-ink-muted">
          {stamp(i.started)} 至 {stamp(i.ended)} · {i.component} · 匹配 {i.samples} 条
          {i.limited && " · 部分采样"}<br />标注 {i.label_id} · v{i.revision}
        </p>
      ))}
    </article>
  );
}

export function FleetBenchmarks({ device }: { device: Device }) {
  return <Panel key={device.id + "/" + device.revision} device={device} />;
}

function Panel({ device }: { device: Device }) {
  const [open, setOpen] = useState(false);
  const [axis, setAxis] = useState("");
  const [condition, setCondition] = useState("");
  const query = useQuery({
    queryKey: ["fleet", "benchmarks", device.id, device.revision, axis, condition],
    queryFn: () => get<Snapshot>(
      "/devices/" + encodeURIComponent(device.id) + "/benchmarks", { axis, condition },
    ),
    enabled: open,
    retry: false,
    refetchOnWindowFocus: false,
  });
  const data = query.isError ? undefined : query.data;
  const result = data?.result;
  return (
    <details className={card} onToggle={e => setOpen(e.currentTarget.open)}>
      <summary className="cursor-pointer text-base font-semibold">
        同型号设备对比 · 人工标注正常区间 · {environment(device)}
      </summary>
      <div className="flex flex-wrap items-end gap-3">
        <label className="min-w-0 flex-1">关节位置
          <select className={field} value={axis} onChange={e => {
            setAxis(e.target.value);
            setCondition("");
          }}>
            <option value="">最近关节{!axis && result ? " · " + componentName(result.axis) : ""}</option>
            {data?.axes.map(v => <option key={v} value={v}>{componentName(v)}</option>)}
            {axis && !data?.axes.includes(axis) && <option value={axis}>{componentName(axis)}</option>}
          </select>
        </label>
        <label className="min-w-0 flex-1">工况
          <select className={field} value={condition} onChange={e => setCondition(e.target.value)}>
            <option value="">最近工况{!condition && result ? " · " + result.condition : ""}</option>
            {data?.conditions.map(v => <option key={v} value={v}>{v}</option>)}
            {condition && !data?.conditions.includes(condition) && <option value={condition}>{condition}</option>}
          </select>
        </label>
        <Button size="sm" disabled={query.isFetching} onClick={() => void query.refetch()}>
          {query.isFetching ? "正在比较…" : "刷新对比"}
        </Button>
      </div>
      {query.error && <p role="alert">{query.error.message}</p>}
      {data && (
        <p className="text-xs text-ink-muted">
          {data.model} · {data.archive ? "文件回放" : "在线采集"} · 仅比较其他设备在同工况、同位置的人工正常标注。
          各指标至少需要 {data.minimum_peers} 台参考设备，每台及本机至少 {data.minimum_windows} 个不同秒的读数。
          {data.limited && " 已达查询上限，本次仅采用部分区间或采样。"}
        </p>
      )}
      {data && !result && (
        <p>没有可比较的本机读数。请核对当前配置、工况与关节命名，或重新选择位置。</p>
      )}
      {result && data && (
        <>
          <div className="space-y-1">
            <p>{componentName(result.axis)} · {result.condition} · 最近 {data.target_seconds} 秒采样快照</p>
            <p className="break-all text-xs text-ink-muted">
              {stamp(result.start)} 至 {stamp(result.at)} · 原始部件 {result.components.join("、")}
            </p>
          </div>
          <div className="grid gap-3 md:grid-cols-3">
            {result.signals.map(row => <Signal key={row.signal} data={row} />)}
          </div>
          {result.sources.length ? (
            <details className="space-y-3">
              <summary className="cursor-pointer font-medium">
                查看参考来源 · {result.sources.length} 台有匹配读数，按指标分别计数
              </summary>
              {result.sources.map(peer => <Evidence key={peer.device_id} peer={peer} />)}
            </details>
          ) : (
            <p>暂无匹配的正常区间。请在其他同型号设备的评估页标注已核实的正常时段，随后刷新对比。</p>
          )}
          <p className="text-xs text-ink-muted">
            每台设备按秒取中位数，再对各秒取中位数。每台设备权重相同。差值超出参考幅度时，请先核对负载和采样条件。
            快照仅供人工复核，未按现场故障校准。
          </p>
        </>
      )}
    </details>
  );
}
