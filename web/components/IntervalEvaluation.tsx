"use client";

import { QuietState } from "./Workspace";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "./ui/primitives";
import { ApiError } from "@/lib/api/client";
import { card, detail, environment, field, get, link, post, stamp,
  type Device, type History, type Page } from "@/lib/fleet";
import { componentName } from "@/lib/vocabulary";
import { duration } from "@/lib/run-stats";

const absent = {
  no_samples: "无遥测",
  no_candidate: "未触发候选",
  no_report: "无可用调查报告",
  unresolved: "待人工或裁决不全",
  decided: "已判定",
};

type Label = {
  label_id: string;
  revision: number;
  component: string;
  started: number;
  ended: number;
  fault_at: number | null;
  kind: "normal" | "fault";
  note: string;
};
type Outcome = "tp" | "fp" | "tn" | "fn" | null;
type Interval = Label & {
  rule: boolean | null;
  ai: boolean | null;
  rule_outcome?: Outcome;
  ai_outcome?: Outcome;
  status: keyof typeof absent;
  candidates: number;
};
type Scores = {
  tp: number; fp: number; fn: number; tn: number; decided: number;
  precision: number | null; recall: number | null; f1: number | null;
  lead_s: number | null; timed_hits: number;
  decided_normals?: number; decided_faults?: number;
  false_positive_rate?: number | null; false_negative_rate?: number | null;
  normal_label_union_s?: number; fp_per_24h_normal_label?: number | null;
  lead_p25_s?: number | null; lead_p75_s?: number | null;
};
type SampleCounts = {
  with_samples: number; no_samples: number; decided: number; undecided: number;
  sampled_faults: number; decided_faults: number; decision_coverage: number | null;
};
type SampleSummary = {
  fault_labels: number;
  rule: SampleCounts;
  ai: SampleCounts;
  ai_undecided: { no_candidate: number; no_report: number; unresolved: number };
};
type Results = Page<Interval> & {
  paired: number;
  sample_summary?: SampleSummary;
  rule: Scores;
  paired_rule: Scores;
  paired_ai: Scores;
  runs: {
    successes: number; timed: number; priced: number;
    median_ms: number | null; mean_usd: number | null;
  };
};

const percent = (n?: number | null) => n == null ? "—" : (n * 100).toFixed(1) + "%";
const errorTag = (outcome?: Outcome) =>
  outcome === "fp" ? "（误报）" : outcome === "fn" ? "（漏检）" : "";
const message = (e: Error) =>
  e instanceof ApiError && typeof e.detail === "string" ? e.detail : e.message;
function local(t?: number | null) {
  if (t == null) return "";
  const date = new Date(t * 1000);
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 23);
}
const epoch = (date: string) => new Date(date).getTime() / 1000;

function Coverage({ summary }: { summary: SampleSummary }) {
  const pending = summary.ai_undecided;
  return (
    <div className="space-y-2">
      <div className="grid gap-3 md:grid-cols-2">
        {([["规则", summary.rule], ["AI", summary.ai]] as const).map(([name, counts]) => (
          <section key={name} aria-label={name + "样本统计"}
            className="space-y-1 rounded-lg border border-rule p-3 text-sm tabular-nums">
            <h3 className="flex flex-wrap justify-between gap-x-3 font-semibold">
              <span>{name} · 结论覆盖率</span>
              <span>{percent(counts.decision_coverage)}</span>
            </h3>
            <p>有遥测 {counts.with_samples} 段 · 可判 {counts.decided} 段 · 未决 {counts.undecided} 段 · 无遥测 {counts.no_samples} 段</p>
            <p>故障标注中，有遥测 {counts.sampled_faults} 段，可判 {counts.decided_faults} 段。</p>
          </section>
        ))}
      </div>
      {summary.ai.undecided > 0 && <p className="text-sm">
        AI 未决明细 · 无候选 {pending.no_candidate} 段 · 无可用报告 {pending.no_report} 段 · 待人工或裁决不全 {pending.unresolved} 段
      </p>}
      <p className="text-xs text-ink-muted">
        结论覆盖率 = 可判区间数 / 有遥测区间数。未决区间不计入该方法的评分，无遥测区间单列。分母为零时显示 —。
      </p>
    </div>
  );
}

function Metrics({ results: r, estimated }: { results: Results; estimated: boolean }) {
  const runs = r.runs;
  const scopes = [["规则 · 有遥测", r.rule], ["规则 · 共同样本", r.paired_rule],
    ["AI · 共同样本", r.paired_ai]] as const;
  const showRates = scopes.every(([, m]) => m.decided_normals != null && m.decided_faults != null);
  return (
    <div className="space-y-3">
      <p>独立标注 {r.total} 段
        {r.sample_summary && <> · 故障标注 {r.sample_summary.fault_labels} 段</>} · 规则和 AI 可比较 {r.paired} 段</p>
      {r.sample_summary ? <Coverage summary={r.sample_summary} /> :
        <p>有遥测 {r.rule.decided} 段 · AI 明确判定覆盖率 {percent(r.rule.decided ? r.paired / r.rule.decided : null)}</p>}
      {showRates && <div className="space-y-2">
        <div className="overflow-x-auto">
          <table aria-label="误报与漏检" className="w-full whitespace-nowrap text-left text-sm tabular-nums">
            <thead><tr>
              {["范围", "正常可判段", "误报段", "误报率", "故障可判段", "漏检段", "漏检率",
                "正常标注时长", "折算误报段 / 24 小时"].map(k =>
                <th className="p-2" key={k}>{k}</th>)}
            </tr></thead>
            <tbody>
              {scopes.map(([title, m]) => (
                <tr key={title} className="border-t border-rule">
                  <th scope="row" className="p-2 font-normal">{title}</th>
                  <td className="p-2">{m.decided_normals}</td>
                  <td className="p-2">{m.fp}</td>
                  <td className="p-2">{percent(m.false_positive_rate)}</td>
                  <td className="p-2">{m.decided_faults}</td>
                  <td className="p-2">{m.fn}</td>
                  <td className="p-2">{percent(m.false_negative_rate)}</td>
                  <td className="p-2">{m.normal_label_union_s ? duration(m.normal_label_union_s * 1000) : "—"}</td>
                  <td className="p-2">{m.fp_per_24h_normal_label?.toLocaleString("zh-CN", { maximumSignificantDigits: 4 }) ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="text-xs text-ink-muted">
          每个部件的同一标注最多记一段误报。按本设备可判的正常标注时长折算，不同部件的误报分别计数，重叠时长只算一次。
          标注时长不能代表实际在线时长。无可判样本时相应比率显示 —。
        </p>
      </div>}
      <div className="overflow-x-auto">
        <table aria-label="检测表现与提前量" className="w-full whitespace-nowrap text-left text-sm tabular-nums">
          <thead><tr>
            {["范围", "区间", "命中", "正确排除", ...(showRates ? [] : ["误报", "漏报"]),
              "精确率", "召回率", "F1", "提前量中位数"].map(k =>
              <th className="p-2" key={k}>{k}</th>)}
          </tr></thead>
          <tbody>
            {scopes.map(([title, m]) => (
              <tr key={title} className="border-t border-rule">
                <td className="p-2">{title}</td>
                {[m.decided, m.tp, m.tn, ...(showRates ? [] : [m.fp, m.fn]),
                  percent(m.precision), percent(m.recall), percent(m.f1)]
                  .map((v, i) => <td className="p-2" key={i}>{v}</td>)}
                <td className="p-2">
                  {m.lead_s == null ? "—" : m.lead_s.toFixed(2) + " 秒（" + m.timed_hits + " 段）"}
                  {m.lead_p25_s != null && m.lead_p75_s != null &&
                    <span className="block text-xs text-ink-muted">P25–P75 为 {m.lead_p25_s.toFixed(2)} 至 {m.lead_p75_s.toFixed(2)} 秒</span>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p>关联成功调查 {runs.successes} 次 · 耗时中位数 {duration(runs.median_ms)}（{runs.timed} 次）
        · 单次{estimated ? "估算" : "已记录"}费用均值 {runs.mean_usd == null ? "—" : "$" + runs.mean_usd.toFixed(6)}
        （{runs.priced} 次）</p>
      <p className="text-xs text-ink-muted">
        有遥测时，规则按候选是否命中规则判定，无候选按未触发计。AI 只要确认一条候选即判故障，存在候选且全部被排除才判正常。
        共同样本仅含双方均可判的区间。
        提前量取人工故障时刻减首次命中的候选起点，AI 取被确认的候选起点，未扣调查时间。负值表示晚于故障。
        {showRates && "有 4 段及以上的命中记录带故障时刻，才展示提前量的第 25 和 75 百分位。"}
        费用和耗时仅用有记录的成功调查，未计价显示 —。
      </p>
    </div>
  );
}

function range(points: History["items"], component: string) {
  const times = points.filter(p => p.component_ref === component)
    .map(p => Date.parse(p.occurred_at)).filter(Number.isFinite);
  return times.length ? {
    start: local(Math.min(...times) / 1000),
    end: local((Math.max(...times) + 1) / 1000),
  } : undefined;
}

export function ReplayLabel({ device, points }: { device: Device; points: History["items"] }) {
  const [state, change] = useState<"idle" | "editing" | "saved">("idle");
  const [part, pick] = useState(points.at(-1)?.component_ref ?? "");
  if (state === "editing") {
    return <Editor device={device} replay={{ part, points }}
      close={saved => change(saved ? "saved" : "idle")} />;
  }
  return (
    <div className={card + " flex flex-wrap items-center gap-3"}>
      <label>本页回放部件
        <select className={field} value={part} onChange={e => pick(e.target.value)}>
          {Array.from(new Set(points.map(p => p.component_ref))).map(k =>
            <option key={k} value={k}>{componentName(k)} · {k}</option>)}
        </select>
      </label>
      <Button disabled={!part} onClick={() => change("editing")}>标注此部件的回放区间</Button>
      {state === "saved" && <span role="status">已保存到评估看板</span>}
      <Link className={link} href={{ pathname: "/evals", query: { device: device.id } }}>查看本机评估 →</Link>
    </div>
  );
}

function Editor({ device, row, replay, close }: {
  device: Device; row?: Interval; close: (saved?: boolean) => void;
  replay?: { part: string; points: History["items"] };
}) {
  const cache = useQueryClient();
  const [component, setPart] = useState(row?.component ?? replay?.part ?? "");
  const [initial] = useState(() => replay && range(replay.points, replay.part));
  const [start, setStart] = useState(initial?.start ?? local(row?.started));
  const [end, setEnd] = useState(initial?.end ?? local(row?.ended));
  const [fault, setFault] = useState(local(row?.fault_at));
  const [kind, decide] = useState<Label["kind"] | "">(row?.kind ?? "");
  const [note, describe] = useState(row?.note ?? "");
  const [withdraw, setWithdraw] = useState(false);
  const path = "/devices/" + encodeURIComponent(device.id);
  const recent = useQuery({
    queryKey: ["fleet", "label-preview", device.id],
    enabled: !replay,
    queryFn: () => get<History>(path + "/history", { limit: 240 }),
    retry: false, refetchOnWindowFocus: false,
  });
  const points = replay?.points ?? recent.data?.items ?? [];
  const parts = Array.from(new Set(points.map(p => p.component_ref)));
  const save = useMutation({
    mutationFn: async () => {
      const first = epoch(start), last = epoch(end);
      if (!component.trim() || !note.trim() || !(last > first))
        throw Error("请填写部件、有效时间区间及判断依据。");
      const at = !withdraw && kind === "fault" && fault ? epoch(fault) : null;
      if (at != null && !(first <= at && at < last)) throw Error("故障时刻需在所选区间内，不含结束时刻。");
      return post(path + "/labels", {
        label_id: row?.label_id ?? "", revision: row?.revision ?? 0, component: component.trim(),
        started: first, ended: last, fault_at: at, kind: withdraw ? "withdrawn" : kind, note,
      });
    },
    onSuccess: () => {
      void cache.invalidateQueries({ queryKey: ["fleet", "evaluation", device.id] });
      void cache.invalidateQueries({ queryKey: ["fleet", "benchmarks"] });
      close(true);
    },
  });

  function fill() {
    const key = component || points.at(-1)?.component_ref;
    const bounds = key && range(points, key);
    if (key && bounds) {
      setPart(key);
      setStart(bounds.start);
      setEnd(bounds.end);
      setFault("");
    }
  }

  return (
    <form className={card} onSubmit={e => { e.preventDefault(); save.mutate(); }}>
      <strong>{row ? "修改标注 · 版本 " + row.revision : "新增独立标注"} · {environment(device)} · {device.serial}</strong>
      <p className="text-xs text-ink-muted">用本地时间登记，包含起点、不含终点。即使没有告警也能标注。请依据现场记录或仿真注入记录填写。</p>
      <div className="grid items-end gap-3 md:grid-cols-3">
        <label>部件编号
          <input className={field} value={component} placeholder="joint_motor.front_left_hip"
            list="interval-components" required maxLength={120} pattern={String.raw`joint_motor\.[a-zA-Z0-9_.\-]+`}
            onChange={e => setPart(e.target.value)} />
          <datalist id="interval-components">
            {parts.map(k => <option key={k} value={k}>{componentName(k)}</option>)}
          </datalist>
        </label>
        <label>起始时间<input className={field} type="datetime-local" step="0.001" required
          value={start} onChange={e => setStart(e.target.value)} /></label>
        <label>结束时间<input className={field} type="datetime-local" step="0.001" required
          value={end} onChange={e => setEnd(e.target.value)} /></label>
      </div>
      {!row && <Button type="button" size="sm" onClick={fill}
        disabled={!points.length || (!!component && !parts.includes(component))}>
        {replay ? "重新填入当前页该部件的采样范围" : "从最近 240 条遥测填入该部件时间范围"}
      </Button>}
      {replay && <p>已按当前页该部件的首末采样填入时间，结束时刻加 1 毫秒。请核对并按实际情况调整。</p>}
      {!replay && recent.error && <p>无法读取预览，仍可手填部件与时间。</p>}
      <div className="grid gap-3 md:grid-cols-2">
        <label>实际情况<select className={field} value={kind} required
          onChange={e => decide(e.target.value as Label["kind"])}>
          <option value="" disabled>请依据记录选择</option>
          <option value="fault">故障</option><option value="normal">正常</option>
        </select></label>
        {kind === "fault" && <label>故障发生时刻（可选）<input className={field}
          type="datetime-local" step="0.001" value={fault} onChange={e => setFault(e.target.value)} /></label>}
      </div>
      <label className="block">判断依据<textarea className={field} required maxLength={1000}
        value={note} onChange={e => describe(e.target.value)} /></label>
      {row && <label className="block"><input type="checkbox" checked={withdraw}
        onChange={e => setWithdraw(e.target.checked)} /> 撤回此标注，保留历史版本并从评估中移除</label>}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" variant={withdraw ? "danger" : "primary"} disabled={save.isPending}>
          {withdraw ? "确认撤回" : "保存标注"}
        </Button>
        <Button type="button" disabled={save.isPending} onClick={() => close()}>取消</Button>
      </div>
      {save.error && <p role="alert">{message(save.error)}</p>}
    </form>
  );
}

function DeviceResults({ device }: { device: Device }) {
  const [offset, page] = useState(0);
  const [edit, select] = useState<Interval | "new" | null>(null);
  const [rates, price] = useState<{ input_usd?: number; output_usd?: number }>({});
  const [component, filter] = useState("");
  const path = "/devices/" + encodeURIComponent(device.id) + "/evaluation";
  const result = useQuery({
    queryKey: ["fleet", "evaluation", device.id, offset, rates, component],
    queryFn: () => get<Results>(path, { ...rates, component, offset, limit: 25 }),
    retry: false,
  });
  const download = useMutation({
    mutationFn: async () => {
      const report = await get<Results>(path, { ...rates, component, export: "true" });
      const file = new Blob([JSON.stringify(report, null, 2)], { type: "application/json" });
      const href = URL.createObjectURL(file);
      const anchor = document.createElement("a");
      anchor.href = href;
      anchor.download = device.id + "-evaluation-" + Date.now() + ".json";
      anchor.click();
      window.setTimeout(() => URL.revokeObjectURL(href), 1000);
    },
  });
  const r = result.data;
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap gap-3">
        <Button disabled={!!edit} onClick={() => select("new")} variant="primary">新增区间标注</Button>
        <Button onClick={() => void result.refetch()} disabled={result.isFetching}>刷新结果</Button>
        <Button disabled={!r?.total || download.isPending || !!edit} onClick={() => download.mutate()}>
          {download.isPending ? "正在导出…" : "导出全部匹配区间与统计 JSON"}
        </Button>
        <Link className={link} href={detail(device.id)}>打开设备回放 →</Link>
      </div>
      {download.error && <p role="alert">{message(download.error)}</p>}
      {component && <p>当前仅统计 {componentName(component)} · {component}{" "}
        <button type="button" className={link} onClick={() => { filter(""); page(0); }}>
          恢复全部部件
        </button>
      </p>}
      {edit && <Editor device={device} row={edit === "new" ? undefined : edit}
        close={() => select(null)} />}
      <details>
        <summary className="cursor-pointer">调查费用单价（美元 / 百万 Token）</summary>
        <form className="mt-3 flex flex-wrap items-end gap-3" onSubmit={e => {
          e.preventDefault();
          const v = new FormData(e.currentTarget);
          price({ input_usd: Number(v.get("input")), output_usd: Number(v.get("output")) });
        }}>
          <label>输入<input className={field} type="number" min="0" max="1000000000" step="any" name="input" required /></label>
          <label>输出<input className={field} type="number" min="0" max="1000000000" step="any" name="output" required /></label>
          <Button type="submit">按单价估算</Button>
          <Button type="reset" onClick={() => price({})}>使用已记录费用</Button>
        </form>
      </details>
      {result.isLoading && <p>正在读取区间…</p>}
      {result.error && <p role="alert">{message(result.error)}</p>}
      {r && <>
        <Metrics results={r} estimated={rates.input_usd != null} />
        {!r.total && <p>尚无独立标注，请分别记录已知的故障和正常时段。</p>}
        <div className="max-h-96 space-y-3 overflow-auto">
          {r.items.map(item => (
            <div className="space-y-1 border-t border-rule py-2" key={item.label_id}>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <strong>{componentName(item.component)} · {item.kind === "fault" ? "故障" : "正常"} · 版本 {item.revision}</strong>
                <Button size="sm" disabled={!!edit} onClick={() => select(item)}>修改或撤回</Button>
              </div>
              <p>{stamp(item.started)} 至 {stamp(item.ended)}{item.fault_at != null && " · 故障 " + stamp(item.fault_at)}</p>
              <p>规则 {item.rule == null ? "缺少遥测" : item.rule ? "触发" : "未触发"}{errorTag(item.rule_outcome)} · AI {
                item.ai == null ? absent[item.status] : item.ai ? "确认故障" : "排除故障"
              }{errorTag(item.ai_outcome)} · 候选 {item.candidates} 条</p>
              <p className="break-words text-ink-muted">{item.note}</p>
              <div className="flex flex-wrap gap-3">
                {!component && <button type="button" className={link}
                  onClick={() => { filter(item.component); page(0); }}>仅统计此部件</button>}
                <Link className={link} href={{ pathname: detail(device.id),
                  query: { component: item.component, at: item.fault_at ?? item.started },
                }}>回放{item.fault_at != null ? "故障时刻" : "标注起点"}前后 30 秒 →</Link>
              </div>
            </div>
          ))}
        </div>
        <div className="flex gap-3">
          {offset > 0 && <Button size="sm" onClick={() => page(offset - 25)}>上一页</Button>}
          {offset + 25 < r.total && <Button size="sm" onClick={() => page(offset + 25)}>下一页</Button>}
        </div>
      </>}
    </div>
  );
}

export function IntervalEvaluation() {
  const device = useSearchParams().get("device") ?? "";
  return <EvaluationList key={device} initial={device} />;
}

function EvaluationList({ initial }: { initial: string }) {
  const [source, filter] = useState(initial.startsWith("fleet.live.") ? "live" : "simulation");
  const [pinned, pin] = useState(initial);
  const [offset, page] = useState(0);
  const [key, choose] = useState("");
  const inventory = useQuery({
    queryKey: ["fleet", "evaluation-devices", source, offset, pinned],
    queryFn: () => get<Page<Device>>("/devices", { source, device_id: pinned, offset, limit: 100 }),
    retry: false,
  });
  const data = inventory.data;
  const device = data?.items.find(d => d.id === key) ?? data?.items[0];
  return (
    <section className={card}>
      <h2 className="text-base font-semibold">独立区间评估 · 规则与 AI</h2>
      <p className="text-xs text-ink-muted">
        {source === "simulation" ? "仿真数据仅用于验证流程，不能代表现场预警精度。" : "真机结果仅覆盖已标注的设备、部件和工况。"}
        按设备、部件匹配标注，请覆盖未触发告警的正常和故障区间。
      </p>
      <div className="flex flex-wrap items-end gap-3">
        <label>数据来源<select className={field} value={source}
          onChange={e => { filter(e.target.value); pin(""); page(0); choose(""); }}>
          <option value="simulation">仿真</option><option value="live">真机</option>
        </select></label>
        <label className="min-w-48">设备<select className={field} value={device?.id ?? ""} disabled={!device}
          onChange={e => choose(e.target.value)}>
          {!device && <option value="">暂无可选设备</option>}
          {data?.items.map(d => <option key={d.id} value={d.id}>{d.name || d.serial} · {d.serial}</option>)}
        </select></label>
        {pinned && <Button onClick={() => pin("")}>查看全部设备</Button>}
        {offset > 0 && <Button onClick={() => { page(offset - 100); choose(""); }}>上一组设备</Button>}
        {data && offset + 100 < data.total && <Button onClick={() => { page(offset + 100); choose(""); }}>下一组设备</Button>}
      </div>
      {inventory.isLoading && "正在读取设备…"}
      {inventory.error && <p role="alert">{message(inventory.error)}</p>}
      {data?.total === 0 && <QuietState icon="device"><Link className={link} href="/devices">
        {pinned ? "未找到此设备，请核对设备档案 →" : "先登记此来源的设备 →"}
      </Link></QuietState>}
      {device && <DeviceResults key={device.id} device={device} />}
    </section>
  );
}
