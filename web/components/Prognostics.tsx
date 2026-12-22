"use client";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Button } from "./ui/primitives";
import { loadLabels } from "./DeviceLifecycle";
import { card, environment, field, get, stamp, type Device } from "@/lib/fleet";
import { componentName } from "@/lib/vocabulary";

const metrics = {
  temperature: ["温度", "°C"],
  current: ["电流绝对值", "A"],
  torque: ["扭矩绝对值", "N·m"],
} as const;
const verdicts = {
  unknown: "窗口不足",
  reference: "仅供回顾",
  stable: "未见持续升高",
  drift: "持续偏高，需复核",
};
type Signal = {
  signal: keyof typeof metrics;
  last: number;
  buckets: number;
  reference_count: number;
  recent: number;
  baseline: number | null;
  delta: number | null;
  minimum_delta: number | null;
  historical_shift: boolean;
  status: keyof typeof verdicts;
};
type Prognosis = {
  component: string;
  condition: string;
  conditions: string[];
  at: number | null;
  labelled: boolean;
  recent: boolean;
  cycle_id: string | null;
  serial: string | null;
  installed: number | null;
  meter_recorded: number | null;
  life: {
    age_h: number | null;
    median_h: number | null;
    failed: number;
    censored: number;
    cohort: {
      part_model: string;
      load_class: keyof typeof loadLabels;
      axis: string;
      status: "incomplete" | "no_matches" | "insufficient" | "supported";
      unknown: number;
      different: number;
      failed: number;
      censored: number;
    } | null;
    eligible: number;
    eligible_failures: number;
    note: string | null;
    horizons: { hours: number; survival: number; at_risk: number }[];
  };
  signals: Signal[];
  advice: string[];
  bucket_seconds: number;
  reference_min: number;
  recent_min: number;
  lookback: number;
};
type Response = { components: string[]; result: Prognosis | null };

const label = (condition: string) => condition === "unknown" ? "未标注工况" : condition;
const decimal = (n: number | null) => n == null ? "—" : n.toLocaleString("zh-CN", {
  maximumFractionDigits: 2,
});

function Comparison({ signal: s }: { signal: Signal }) {
  const [name, unit] = metrics[s.signal];
  return (
    <article className="space-y-2 rounded-lg border border-rule p-3">
      <div className="flex flex-wrap justify-between gap-2">
        <strong>{name} · {unit}</strong>
        <span className={s.historical_shift ? "font-medium text-amber-600" : "text-ink-muted"}>
          {s.historical_shift && s.status === "reference" ? "历史窗口持续偏高" : verdicts[s.status]}
        </span>
      </div>
      <div className="grid grid-cols-3 gap-2 tabular-nums">
        <div><p className="text-xs text-ink-muted">参考中位数</p>{decimal(s.baseline)}</div>
        <div><p className="text-xs text-ink-muted">近期中位数</p>{decimal(s.recent)}</div>
        <div><p className="text-xs text-ink-muted">变化量</p>{s.delta != null && s.delta > 0 ? "+" : ""}{decimal(s.delta)}</div>
      </div>
      <p className="text-xs text-ink-muted">
        参考 {s.reference_count} 窗 · 总计 {s.buckets} 窗
        {s.minimum_delta != null && " · 升高判定幅度 " + decimal(s.minimum_delta) + " " + unit}
      </p>
      <p className="text-xs text-ink-muted">末次采样 {stamp(s.last)}</p>
    </article>
  );
}

function LifeEstimate({ result: r }: { result: Prognosis }) {
  const life = r.life;
  const group = life.cohort;
  return (
    <section className="space-y-2 border-t border-rule pt-3">
      <h3 className="font-semibold">在用部件 · 剩余寿命估算</h3>
      {r.cycle_id && (
        <>
          <p className="break-all">
            {r.serial || "未登记序列号"} · 安装于 {r.installed == null ? "—" : stamp(r.installed)}
            {r.meter_recorded != null && " · 工时记录 " + stamp(r.meter_recorded)}
          </p>
          {group && (
            <div className="space-y-1 rounded-lg border border-rule p-3">
              <p className="break-all">
                {group.axis ? componentName(group.axis) : "关节位置未确认"}
                {" · "}{group.part_model || "型号未知"} · {loadLabels[group.load_class]}
              </p>
              <p className="text-xs text-ink-muted">
                {group.status === "incomplete" ? "在用件分组资料不完整，暂不匹配样本。" :
                  <>其他候选周期 {life.failed + life.censored} 个 · 分组资料缺失 {group.unknown} 个
                    {" · "}型号或负载不同 {group.different} 个 · 可比 {group.failed + group.censored} 个</>}
              </p>
              {group.status === "incomplete" &&
                <a className="text-teal-600 hover:underline" href="#lifecycle">前往部件档案补录</a>}
            </div>
          )}
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
            <div><p className="text-xs text-ink-muted">累计运行小时</p><strong>{decimal(life.age_h)}</strong></div>
            <div><p className="text-xs text-ink-muted">剩余小时中位数</p>
              <strong>{life.median_h == null ? "未知" : decimal(life.median_h)}</strong>
            </div>
            <div><p className="text-xs text-ink-muted">可比周期 · 失效 / 右删失</p>
              <strong>{group?.failed ?? 0} / {group?.censored ?? 0}</strong>
            </div>
            <div><p className="text-xs text-ink-muted">超过当前时长 · 总数 / 失效</p>
              <strong>{life.eligible} / {life.eligible_failures}</strong>
            </div>
          </div>
        </>
      )}
      {life.note && <p>{life.note}</p>}
      {!!life.horizons.length && (
        <div className="flex flex-wrap gap-3">
          {life.horizons.map(h => (
            <div key={h.hours} className="rounded-md border border-rule px-3 py-2">
              <div>再运行 {h.hours} h 的条件生存率</div>
              <strong>{(100 * h.survival).toFixed(1)}%</strong>
              <span className="text-xs text-ink-muted"> · 时点前风险集 {h.at_risk} 个周期</span>
            </div>
          ))}
        </div>
      )}
      <p className="text-xs text-ink-muted">
        Kaplan–Meier 估计仅使用同租户、同来源、同位置、同部件型号和相同长期负载的其他生命周期。
        仍在运行、预防性更换和退役按右删失处理。工况筛选仅影响上方基线，长期负载来自人工登记。
        未合并历史工单，未验证现场寿命，不能据此承诺安全运行时长。
      </p>
    </section>
  );
}

export function Prognostics({ device }: { device: Device }) {
  return <Panel key={device.id + "/" + device.revision} device={device} />;
}

function Panel({ device }: { device: Device }) {
  const [enabled, open] = useState(false);
  const [component, pick] = useState("");
  const [condition, choose] = useState("");
  const query = useQuery({
    queryKey: ["fleet", "prognostics", device.id, device.revision, component, condition],
    queryFn: () => get<Response>(
      "/devices/" + encodeURIComponent(device.id) + "/prognostics",
      { component, condition },
    ),
    enabled,
    retry: false,
    refetchOnWindowFocus: false,
    staleTime: 30000,
  });
  const r = query.data?.result;
  return (
    <details className={card} onToggle={e => open(e.currentTarget.open)}>
      <summary className="cursor-pointer text-base font-semibold">
        预测维护 · 工况基线与右删失寿命估算 · {environment(device)}
      </summary>
      <div className="flex flex-wrap items-end gap-3">
        {device.channel === "dds" && <p className="w-full text-xs text-ink-muted">
          DDS 固定工况 · {device.dds_condition || "未设置"} · 此标签由人工登记，工况变化时请修改设备配置。
        </p>}
        <label className="min-w-0 flex-1">部件
          <select className={field} value={component} onChange={e => {
            pick(e.target.value);
            choose("");
          }}>
            <option value="">默认部件{!component && r ? " · " + componentName(r.component) : ""}</option>
            {query.data?.components.map(k => (
              <option key={k} value={k}>{componentName(k)}</option>
            ))}
            {component && !query.data?.components.includes(component) &&
              <option value={component}>{componentName(component)}</option>}
          </select>
        </label>
        <label className="min-w-0 flex-1">对比工况
          <select className={field} value={condition} onChange={e => choose(e.target.value)}>
            <option value="">最近工况{!condition && r ? " · " + label(r.condition) : ""}</option>
            {r?.conditions.map(c => <option key={c} value={c}>{label(c)}</option>)}
            {condition && !r?.conditions.includes(condition) &&
              <option value={condition}>{label(condition)}</option>}
          </select>
        </label>
        <Button size="sm" disabled={query.isFetching} onClick={() => void query.refetch()}>
          {query.isFetching ? "正在分析…" : "刷新分析"}
        </Button>
      </div>
      {query.error && <p role="alert">{query.error.message}</p>}
      {query.data && !r && <p>暂无在用周期或近期遥测，请先登记部件或导入记录。</p>}
      {r && (
        <>
          <p>
            {componentName(r.component)} · {label(r.condition)} · {r.at == null ? "未采集" : stamp(r.at)}
            {" · "}{r.recent && r.labelled && r.cycle_id ? "本次分析快照" : "历史参考或信息不足"}
          </p>
          <p className="text-xs text-ink-muted">
            仅比较当前配置、同工况、同部件的近期样本，最多读取 {r.lookback} 条。
            每 {r.bucket_seconds} 秒取一个中位数。至少需要 {r.reference_min} 个参考窗口和 {r.recent_min} 个独立观测窗口。
          </p>
          <div className="grid gap-3 md:grid-cols-3">
            {r.signals.map(s => <Comparison key={s.signal} signal={s} />)}
          </div>
          <LifeEstimate result={r} />
          <h3 className="font-semibold">建议复核事项</h3>
          {r.advice.length ? (
            <ul className="list-disc space-y-1 pl-5">
              {r.advice.map(t => <li key={t}>{t}</li>)}
            </ul>
          ) : <p>当前分析未产生额外维护建议。</p>}
        </>
      )}
    </details>
  );
}
