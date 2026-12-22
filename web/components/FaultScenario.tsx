"use client";

import { useState, type FormEvent } from "react";
import { Button } from "@/components/ui/primitives";
import { field, type Device } from "@/lib/fleet";
import {
  conditions, createScenario, joints, modes, periods,
  type Scenario, type ScenarioConfig,
} from "@/lib/fault-scenario";
import { minute, type Sample } from "@/lib/telemetry-replay";
import { componentName } from "@/lib/vocabulary";

type Props = { device: Device; preview: (rows: Sample[]) => void };

function localTime(t: number) {
  return new Date(t - new Date(t).getTimezoneOffset() * minute).toISOString().slice(0, 19);
}

function download(run: Scenario) {
  const url = URL.createObjectURL(new Blob([run.rows.map(r => r.raw).join("\n") + "\n"],
    { type: "application/x-ndjson;charset=utf-8" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = run.id + ".jsonl";
  a.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function Preview({ run }: { run: Scenario }) {
  const { config: c, rows, injectionStart, end, faultAt } = run;
  const target = rows.filter(r => r.part === c.part);
  return (
    <div className="space-y-2 rounded border border-rule p-3 text-sm">
      <p className="break-all">
        上次生成 · {run.id} · {modes[c.mode]} · {c.part} · {c.condition} · {rows.length} 条
      </p>
      {c.fullBody && <p>{target.length} 帧 · 12 个关节同步采样 · 下方展示所选部件的趋势</p>}
      <p>种子 {c.seed} · 每 {c.seconds} 秒采样 · 强度 {c.strength}% ·
        正常 {c.normalMinutes} 分钟 · 注入 {c.injectionMinutes} 分钟</p>
      <div className="grid gap-2 sm:grid-cols-3">
        {([["value", "温度", "°C"], ["current", "电流", "A"], ["torque", "扭矩", "N·m"]] as const)
          .map(([key, name, unit]) => {
            const series = target.map(r => r[key]!);
            const low = Math.min(...series), high = Math.max(...series);
            const span = Math.max(2, high - low);
            const boundary = 240 * (injectionStart - c.start) / (end - c.start);
            return (
              <div key={key}>
                <p>{name} {low} – {high} {unit}</p>
                <svg className="w-full" viewBox="0 0 240 54" role="img" aria-label={name + "趋势"}>
                  <rect x={boundary} width={240 - boundary} height="54" fill="#d97706" opacity=".13" />
                  <polyline stroke="currentColor" strokeWidth="1.4" fill="none"
                    points={series.map((v, i) =>
                      (240 * i / series.length) + "," + (49 - 44 * (v - low) / span)).join(" ")} />
                </svg>
              </div>
            );
          })}
      </div>
      <div className="select-text space-y-1 tabular-nums">
        <p>标注参考 · 本地时间，包含起点、不含终点</p>
        <p>正常区间　{localTime(c.start)} 至 {localTime(injectionStart)}</p>
        {faultAt != null && <>
          <p>故障区间　{localTime(injectionStart)} 至 {localTime(end)}（橙色区域）</p>
          <p>设定故障时刻　{localTime(faultAt)}</p>
        </>}
      </div>
      <Button type="button" onClick={() => download(run)}>下载 JSONL</Button>
    </div>
  );
}

function Generator({ device, preview }: Props) {
  const [mode, setMode] = useState<ScenarioConfig["mode"]>("friction");
  const [start, setStart] = useState("");
  const [error, setError] = useState("");
  const [generated, setGenerated] = useState<Scenario>();
  function generate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const number = (name: string) => Number(form.get(name));
    const normalMinutes = number("baseline");
    const injectionMinutes = number("injection");
    const from = start ? Date.parse(start) :
      (Math.floor(Date.now() / minute) - normalMinutes - injectionMinutes) * minute;
    try {
      const run = createScenario(device, {
        mode, start: from, normalMinutes, injectionMinutes, fullBody: form.has("fullBody"),
        condition: form.get("condition") as ScenarioConfig["condition"],
        part: String(form.get("part")), seconds: number("seconds"),
        strength: number("strength"), seed: number("seed"),
      });
      preview(run.rows);
      setGenerated(run);
      setStart(localTime(from));
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : "生成失败，请核对参数。");
    }
  }

  return (
    <details className="my-3 rounded border border-rule p-3">
      <summary className="cursor-pointer font-medium">配置仿真故障</summary>
      <form onSubmit={generate} className="my-3 space-y-3">
        <p>仅在本地生成 {device.serial} · 固件 {device.firmware} 的仿真日志。
          生成后会替换待导入的预览，写入和标注需分别确认。</p>
        <label className="flex items-center gap-2">
          <input type="checkbox" name="fullBody" />
          整机仿真 · 同步生成 12 个关节和机身姿态，仅向所选部件注入故障
        </label>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          <label>场景<select className={field} value={mode}
            onChange={e => setMode(e.target.value as ScenarioConfig["mode"])}>
            {Object.entries(modes).map(([k, name]) => <option key={k} value={k}>{name}</option>)}
          </select></label>
          <label>部件<select name="part" className={field}>
            {joints.map(k => <option key={k} value={k}>{componentName(k)}</option>)}
          </select></label>
          <label>工况<select name="condition" className={field} defaultValue="sim_walk">
            {Object.entries(conditions).map(([k, v]) =>
              <option key={k} value={k}>{v.name} · {k}</option>)}
          </select></label>
          <label>正常段（分钟）<input className={field} type="number" name="baseline"
            required min={1} max={90} defaultValue={8} /></label>
          <label>注入段（分钟）<input className={field} type="number" name="injection"
            required disabled={mode === "normal"} min={1} max={60} defaultValue={2} /></label>
          <label>注入强度（%）<input className={field} type="number" name="strength"
            required disabled={mode === "normal"} min={10} max={150} defaultValue={100} /></label>
          <label>采样间隔（秒）<select className={field} name="seconds" defaultValue={5}>
            {periods.map(s => <option key={s} value={s}>{s}</option>)}
          </select></label>
          <label>随机种子<input className={field} name="seed" type="number" min={0}
            max={999999} defaultValue={17} required /></label>
          <label>本地起点（留空自动倒推）<input className={field} type="datetime-local"
            step={1} value={start} onChange={e => setStart(e.target.value)} /></label>
        </div>
        <p className="text-xs text-ink-muted">
          起点和参数相同可复现同一批事件。改场景后建议选用不重叠的时间段，避免混入已有数据。
          渐变场景以首次达到设定增幅为故障时刻，突变场景取首次注入时刻。
        </p>
        <Button type="submit">生成本地预览</Button>
        {error && <p role="alert">{error} 之前的预览保持不变。</p>}
      </form>
      {generated && <Preview run={generated} />}
    </details>
  );
}

export function FaultScenario(props: Props) {
  const d = props.device;
  if (d.source !== "simulation" || d.channel !== "file") return null;
  return <Generator key={d.id + "/" + d.firmware} {...props} />;
}
