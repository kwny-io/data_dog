"use client";
import { QuietState } from "./Workspace";

import { useState, type FormEvent } from "react";
import Link from "next/link";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/primitives";
import { card, detail, field, get, link, post, stamp, type Device, type Page } from "@/lib/fleet";
import { joints } from "@/lib/fault-scenario";
import { componentName } from "@/lib/vocabulary";

type Source = "simulation" | "live";
const signals: Record<string, [string, string]> = {
  temperature: ["温度", "°C"], current: ["电流", "A"], torque: ["扭矩", "N·m"],
};
const statuses = { overdue: "已到期", due_soon: "即将到期", scheduled: "已排期",
  in_progress: "工单处理中", paused: "已暂停" };
type Subject = {device_id: string; component: string};
type Rule = Subject & { status: keyof typeof statuses; due: number; interval_days: number;
  lead_days: number; enabled: boolean; revision: number; order_id: string };
type Warning = Subject & { warning_id: string; peak_event: string; reason: string; started: number;
  peak: number; limit: number; level: string; replay: boolean; signal: string };
type Overview = {source: Source; schedules: Rule[]; warnings: Warning[]; due_count: number;
  schedule_count: number; warning_count: number};

function Review({ item }: { item: Warning | Rule }) {
  const [note, edit] = useState("");
  const cache = useQueryClient();
  const approve = useMutation({
    mutationFn: () => "warning_id" in item
      ? post("/warnings/" + item.warning_id + "/order",
        { peak_event: item.peak_event, note: note.trim(), from_plan: true })
      : post("/maintenance/approve", { device_id: item.device_id, component: item.component,
        due: item.due, revision: item.revision, note: note.trim() }),
    retry: false,
    onSuccess: () => cache.invalidateQueries({ queryKey: ["fleet"] }),
  });
  return <div className="flex flex-wrap items-center gap-2">
    <input className={field + " max-w-xs"} aria-label="审批依据" placeholder="审批依据"
      maxLength={300} value={note} onChange={e => edit(e.target.value)} />
    <Button size="sm" disabled={!note.trim() || approve.isPending || approve.isSuccess}
      onClick={() => approve.mutate()}>批准建单</Button>
    {approve.error && <p role="alert">{approve.error.message}</p>}
  </div>;
}

function localTime(t: number) {
  const dt = new Date(t * 1000);
  return new Date(dt.getTime() - dt.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}

function Editor({ source, rule, close }: {source: Source; rule?: Rule; close: () => void}) {
  const cache = useQueryClient();
  const devices = useQuery({
    queryKey: ["fleet", "plan-devices", source],
    queryFn: () => get<Page<Device>>("/devices", { source, limit: 500 }),
    enabled: !rule,
  });
  const save = useMutation({
    mutationFn: (body: object) => post("/maintenance/schedules", body),
    retry: false,
    onSuccess: async () => {
      await cache.invalidateQueries({ queryKey: ["fleet", "plans", source] });
      close();
    },
  });
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const data = new FormData(e.currentTarget);
    const due = String(data.get("due"));
    save.mutate({device_id: rule?.device_id ?? data.get("device"), component: rule?.component ?? data.get("part"),
      interval_days: Number(data.get("days")), lead_days: Number(data.get("lead")),
      due: rule && due === localTime(rule.due) ? rule.due : Date.parse(due) / 1000,
      enabled: data.has("enabled"), revision: rule?.revision ?? 0});
  }
  return <form className="space-y-3 rounded-lg border border-rule p-3" onSubmit={submit}>
    {rule ? <p>{rule.device_id} · {componentName(rule.component)}</p> :
      <div className="grid gap-3 md:grid-cols-2">
        <label>设备编号<input name="device" className={field} list="plan-devices" required
          pattern={source === "live" ? "fleet\\.live\\..+" : "fleet\\.simulation\\..+"}
          placeholder={"fleet." + source + ".…"} /></label>
        <datalist id="plan-devices">
          {devices.data?.items.map(d => <option key={d.id} value={d.id}>{d.name || d.serial}</option>)}
        </datalist>
        <label>保养部位<select name="part" className={field}>
          <option value="whole_device">整机</option>
          {joints.map(j => <option key={j} value={j}>{componentName(j)}</option>)}
        </select></label>
      </div>}
    {devices.error && <p role="alert">{devices.error.message}</p>}
    <div className="grid gap-3 sm:grid-cols-3">
      <label>下次保养时间<input type="datetime-local" className={field} name="due" required
        defaultValue={localTime(rule?.due ?? Date.now()/1000 + 86400)} /></label>
      <label>周期（天）<input type="number" min={1} max={3650} className={field}
        defaultValue={rule?.interval_days ?? 30} name="days" required /></label>
      <label>提前提醒（天）<input type="number" min={0} max={365} className={field}
        defaultValue={rule?.lead_days ?? 3} name="lead" required /></label>
    </div>
    <div className="flex flex-wrap items-center gap-3">
      <label><input type="checkbox" name="enabled" defaultChecked={rule?.enabled ?? true} /> 启用提醒</label>
      <Button type="submit" disabled={save.isPending}>保存周期</Button>
      <Button type="button" disabled={save.isPending} onClick={close}>取消</Button>
    </div>
    {save.error && <p role="alert">{save.error.message}</p>}
  </form>;
}

export function MaintenancePlans({ source }: {source: Source}) {
  const [offset, page] = useState(0);
  const [editor, edit] = useState<Rule | "new" | null>(null);
  const query = useQuery({ queryKey: ["fleet", "plans", source, offset], refetchInterval: 15000,
    queryFn: () => get<Overview>("/maintenance/plans", { source, offset, limit: 25 }) });
  const data = query.data?.source === source ? query.data : undefined;
  return <section className={card + " space-y-3"}>
    <div className="flex flex-wrap items-center justify-between gap-3">
      <h2 className="font-semibold">维护审批 · 预警 {data?.warning_count ?? "—"} · 保养提醒 {data?.due_count ?? "—"}</h2>
      <Button size="sm" onClick={() => edit("new")}>新增周期保养</Button>
    </div>
    <p className="text-sm text-ink-muted">在提醒期内批准建单。复检通过后按完成时间计算下次保养。预警建单沿用同一部件的未关闭独立工单，关联正式告警请到监测中心。</p>
    {editor && <Editor key={editor === "new" ? "new" : JSON.stringify(editor)} source={source}
      rule={editor === "new" ? undefined : editor} close={() => edit(null)} />}
    {query.error && <p role="alert">{query.error.message}</p>}
    {data?.warnings?.map(w => <article className="space-y-2 border-t border-rule pt-3" key={w.warning_id + w.peak_event}>
      <strong>{w.replay ? "仿真回放" : "实时预警"} · {w.level === "urgent" ? "优先复核" : "关注"} · {w.device_id} · {componentName(w.component)}</strong>
      <p>{w.reason} · {signals[w.signal]?.[0] ?? w.signal}峰值 {w.peak} / 阈值 {w.limit} {signals[w.signal]?.[1]} · <Link className={link}
        href={{pathname: detail(w.device_id), query: {at: w.started, component: w.component}}}>核对回放</Link></p>
      <Review item={w} />
    </article>)}
    {data?.schedules?.map(r => <article key={JSON.stringify([r.device_id, r.component, r.revision, r.due])}
      className="space-y-2 border-t border-rule pt-3">
      <p><strong>{statuses[r.status]}</strong> · {r.device_id} · {componentName(r.component)}</p>
      <div className="flex flex-wrap items-center gap-3">
        <span>{stamp(r.due)} · 每 {r.interval_days} 天 · 提前 {r.lead_days} 天提醒</span>
        {r.status !== "in_progress" && <Button size="sm" onClick={() => edit(r)}>编辑周期</Button>}
        {r.order_id && <Link className={link} href={{pathname: "/maintenance", query: {order_id: r.order_id}}}>关联工单</Link>}
      </div>
      {["overdue", "due_soon"].includes(r.status) && <Review item={r} />}
    </article>)}
    {data && !data.schedule_count && !data.warning_count && <QuietState icon="time">暂无周期计划或待审批预警</QuietState>}
    {offset > 0 && <Button onClick={() => page(offset - 25)}>上一页计划</Button>}
    {data && offset + 25 < Math.max(data.warning_count, data.schedule_count) &&
      <Button onClick={() => page(offset + 25)}>下一页计划</Button>}
  </section>;
}
