"use client";

import { useState } from "react";
import { Button } from "@/components/ui/primitives";
import type { InvestigationRun } from "@/lib/api/types";
import { duration, runCost, runStats } from "@/lib/run-stats";

type Rates = { input: string; output: string };
const blank: Rates = { input: "", output: "" };
const muted = "text-xs text-ink-muted";
const field = "ml-2 w-28 rounded-md border border-rule-strong bg-panel px-2 py-1 text-sm text-ink";
const cell = "whitespace-nowrap px-3 py-2 text-left";
export const dollars = (v: number | null) =>
  v == null ? "—" : v > 0 && v < 0.000001 ? "<$0.000001" : "$" + v.toFixed(6);
export const modelName = (r: InvestigationRun) => (r.model ?? "").trim();
const valid = (rate: unknown) => typeof rate === "string" && rate.trim() !== "" &&
  Number.isFinite(Number(rate)) && Number(rate) >= 0 && Number(rate) <= 1e9;
const complete = (rates: Rates) => valid(rates.input) && valid(rates.output);
const storageKey = (tenant: string) => "data-dog.investigation-prices.v1." + JSON.stringify(tenant);

function load(tenant: string) {
  const rates = new Map<string, Rates>();
  if (!tenant || typeof window === "undefined") return { rates, blocked: false };
  try {
    const stored: unknown = JSON.parse(localStorage.getItem(storageKey(tenant)) ?? "[]");
    if (!Array.isArray(stored)) return { rates, blocked: true };
    for (const item of stored) {
      if (!Array.isArray(item)) continue;
      const [model, input, output] = item;
      if (typeof model === "string" && model && valid(input) && valid(output)) {
        rates.set(model, { input, output });
      }
    }
    return { rates, blocked: false };
  } catch {
    return { rates, blocked: true };
  }
}

export function usePrices(tenant: string, rows: InvestigationRun[]) {
  const models = [...new Set(rows.map(modelName))];
  const [chosen, choose] = useState<string>();
  const model = chosen != null && models.includes(chosen) ? chosen : models[0] ?? "";
  const [initial] = useState(() => load(tenant));
  const [prices, update] = useState(initial.rates);
  const [message, notify] = useState(initial.blocked ? "无法读取浏览器中的单价，仅支持临时试算。" : "");
  const active = prices.get(model) ?? blank;

  function edit(rates: Rates) {
    update(prev => new Map(prev).set(model, rates));
    notify("尚未保存");
  }

  function persist(clear: boolean) {
    if (clear) edit(blank);
    if (!model || !tenant) {
      notify("未识别租户或模型，仅支持临时试算。");
      return;
    }
    try {
      const current = load(tenant);
      if (current.blocked) throw Error("storage unavailable");
      if (clear) current.rates.delete(model);
      else if (complete(active)) current.rates.set(model, active);
      else return;
      const data = Array.from(current.rates, ([name, r]) => [name, r.input, r.output]);
      if (data.length) localStorage.setItem(storageKey(tenant), JSON.stringify(data));
      else localStorage.removeItem(storageKey(tenant));
      notify(clear ? "已清空该模型单价" : "已保存该模型单价");
    } catch {
      notify("未能写入浏览器，当前修改仅在本页生效。");
    }
  }

  const editor = (
    <details className="text-sm">
      <summary className="text-primary cursor-pointer">按模型单价试算费用（美元 / 百万 Token）</summary>
      <div className="mt-3 flex flex-wrap items-center gap-3">
        <label>计价模型
          <select className={field + " w-auto max-w-64"} value={model}
            onChange={(e) => { choose(e.target.value); notify(""); }}>
            {models.map(m => <option key={m} value={m}>{m || "未记录模型"}</option>)}
          </select>
        </label>
        <Inputs rates={active} change={edit} />
        <Button size="sm" disabled={!tenant || !model || !complete(active)} onClick={() => persist(false)}>
          保存单价
        </Button>
        <Button size="sm" onClick={() => persist(true)}>清空</Button>
      </div>
      <p className={muted + " mt-2"}>
        {tenant && model
          ? "仅在本浏览器按租户和模型保存。清空会移除该模型已保存的单价。"
          : "未识别租户或模型，仅支持临时试算。"}
        填齐后立即试算，以当前单价重算该模型的历史用量，不计缓存折扣。试算与日志费用分列，账单以服务商为准。
      </p>
      {(active.input || active.output) && !complete(active) &&
        <p className="text-warning text-xs">请填写两项单价，范围为 0 到 10 亿美元。</p>}
      {message && <p className={muted} role="status">{message}</p>}
    </details>
  );
  const estimate = (row: InvestigationRun) => {
    const rates = prices.get(modelName(row));
    if (!rates || !complete(rates)) return null;
    const value = runCost(row, rates.input, rates.output);
    return value != null && Number.isFinite(value) ? value : null;
  };
  return { editor, estimate, hasTrial: [...prices.values()].some(complete) };
}

function Inputs({ rates, change, prefix = "" }: {
  rates: Rates;
  change: (rates: Rates) => void;
  prefix?: string;
}) {
  return (["input", "output"] as const).map(key => (
    <label key={key}>{prefix}{key === "input" ? "输入单价" : "输出单价"}
      <input className={field} type="number" min="0" max="1000000000" step="any"
        value={rates[key]} onChange={e => change({ ...rates, [key]: e.target.value })} />
    </label>
  ));
}

type Quote = (row: InvestigationRun) => number | null;
export const logPrice: Quote = r => runCost(r, "", "");

export function costs(rows: InvestigationRun[], quote: Quote) {
  const values = rows.filter(r => r.status === "succeeded").map(quote)
    .filter((n): n is number => n !== null);
  const total = values.length ? values.reduce((a, b) => a + b, 0) : null;
  return { total, priced: values.length, mean: total == null ? null : total / values.length };
}

function localDate(seconds: number) {
  const date = new Date(seconds * 1000);
  if (!Number.isFinite(date.getTime()) || seconds <= 0) return "日期未知";
  return [String(date.getFullYear()), String(date.getMonth() + 1).padStart(2, "0"),
    String(date.getDate()).padStart(2, "0")].join("-");
}

export function CostBreakdown({ rows, estimate }: { rows: InvestigationRun[]; estimate: Quote }) {
  const [dimension, setDimension] = useState("model");
  const groups = new Map<string, InvestigationRun[]>();
  for (const r of rows) {
    if (r.status !== "succeeded") continue;
    const key = dimension === "model" ? modelName(r) : localDate(r.created_at);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key)!.push(r);
  }
  const keys = [...groups.keys()].sort();
  if (dimension === "day") keys.reverse();
  return (
    <section className="space-y-2 text-sm">
      <label>汇总维度
        <select className={field} value={dimension} onChange={e => setDimension(e.target.value)}>
          <option value="model">按模型</option>
          <option value="day">按日期</option>
        </select>
      </label>
      <div className="max-h-60 overflow-auto">
        <table className="w-full tabular-nums" aria-label="成功调查汇总">
          <thead className={muted}><tr>
            {[dimension === "day" ? "本地日期" : "模型", "成功数", "耗时中位数", "总 Token",
              "日志费用合计", "本地试算合计"].map(k => <th className={cell} key={k}>{k}</th>)}
          </tr></thead>
          <tbody>
            {keys.map(key => {
              const batch = groups.get(key)!;
              const stats = runStats(batch, "", "");
              const tokens = batch.reduce((n, r) => n + Math.max(0, r.usage.total_tokens || 0), 0);
              return (
                <tr key={key} className="border-rule border-t">
                  <td className={cell}>{key || "未记录模型"}</td>
                  <td className={cell}>{stats.count}</td>
                  <td className={cell}>{duration(stats.median)}</td>
                  <td className={cell}>{tokens ? tokens.toLocaleString("zh-CN") : "—"}</td>
                  {[logPrice, estimate].map((quote, i) => {
                    const { total, priced } = costs(batch, quote);
                    return <td className={cell} key={i}>{dollars(total)} · {priced} / {batch.length}</td>;
                  })}
                </tr>
              );
            })}
          </tbody>
        </table>
        {!groups.size && <p className={muted}>暂无成功调查可汇总。</p>}
      </div>
      <p className={muted}>费用后方为可计价数 / 成功数。合计仅含已知金额，缺少记录时显示 —。</p>
    </section>
  );
}

export function PricingDemo() {
  const [rates, change] = useState<Rates>({ input: "2", output: "4" });
  const value = complete(rates) ? (2000 * Number(rates.input) + 500 * Number(rates.output)) / 1e6 : null;
  return (
    <details className="border-rule border-t p-4 text-sm">
      <summary className="text-primary cursor-pointer">独立仿真试算</summary>
      <p className={muted + " mt-2"}>
        固定样例 · 输入 2,000 Token，输出 500 Token，调查耗时 3 秒。默认价格仅为示例，单位为美元 / 百万 Token。
        不保存样例单价，不计入调查记录或汇总。
      </p>
      <div className="mt-3 flex flex-wrap items-center gap-3">
        <Inputs rates={rates} change={change} prefix="样例" />
        <strong>样例单次费用 {dollars(value)}</strong>
      </div>
    </details>
  );
}
