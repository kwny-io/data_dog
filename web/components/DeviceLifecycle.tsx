"use client";

import Link from "next/link";
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/primitives";
import { ApiError } from "@/lib/api/client";
import { card, field, get, link, post, stamp, type Device, type Page } from "@/lib/fleet";
import { componentName } from "@/lib/vocabulary";

export type Asset = {
  revision: number;
  group_name: string;
  owner: string;
  hours: number | null;
  updated: number | null;
};

const labels = {
  install: "安装",
  reading: "更新工时",
  failure: "确认失效",
  preventive: "预防性更换",
  retired: "退役",
  active: "在用",
};
type Action = Exclude<keyof typeof labels, "active" | "install">;
type Entry = {
  action: Action | "install";
  hours: number;
  note: string;
  at: number;
  recorded: number;
};
type Cycle = {
  id: string;
  serial: string;
  component: string;
  revision: number;
  installed: number;
  ended: number | null;
  hours: number;
  outcome: "active" | "failure" | "preventive" | "retired";
  order_id: string;
  next_cycle_id: string | null;
  history: Entry[];
};
type ClosedOrder = {
  id: string;
  title: string;
  component: string;
  failure_hours: number | null;
};
type RecordPage = Page<Cycle> & { active: Cycle[]; asset: Asset; orders: ClosedOrder[] };

const joints = ["front_left", "front_right", "rear_left", "rear_right"].flatMap((leg) =>
  ["hip", "thigh", "knee", "calf"].map((axis) => "joint_motor." + leg + "_" + axis),
);
const base = (id: string) => "/devices/" + encodeURIComponent(id);
const read = (data: FormData, name: string) => String(data.get(name) ?? "").trim();
const meter = { type: "number", step: "any", min: 0, max: 10000000, name: "hours" };
const layout = "grid gap-3 sm:grid-cols-2 lg:grid-cols-3";

function errorText(error: Error) {
  if (error instanceof ApiError && typeof error.detail === "string") return error.detail;
  if (error instanceof ApiError && error.status === 422)
    return "请核对部件编号、时间和工时的格式。";
  return error.message;
}

export function AssetEditor({ id, asset }: { id: string; asset: Asset }) {
  const [editing, edit] = useState(false);
  const cache = useQueryClient();
  const save = useMutation({
    mutationFn: (data: FormData) => post(base(id) + "/asset", {
      revision: asset.revision,
      group_name: read(data, "group_name"),
      owner: read(data, "owner"),
      hours: read(data, "hours") || null,
    }),
    onSuccess: async () => {
      await Promise.all([
        cache.invalidateQueries({ queryKey: ["fleet", "assets"] }),
        cache.invalidateQueries({ queryKey: ["fleet", "cycles", id] }),
      ]);
      edit(false);
    },
  });
  if (!editing) {
    return (
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="min-w-0 break-all">
          {asset.group_name || "未分组"} · {asset.owner || "未指定负责人"} · 整机累计{" "}
          {asset.hours == null ? "待登记" : asset.hours + " h"}
        </span>
        <Button size="sm" onClick={() => edit(true)}>编辑档案</Button>
      </div>
    );
  }
  return (
    <form className="space-y-3" onSubmit={e => {
      e.preventDefault();
      save.mutate(new FormData(e.currentTarget));
    }}>
      <div className={layout}>
        <label>设备组
          <input className={field} name="group_name" defaultValue={asset.group_name}
            maxLength={100} placeholder="项目或场地，留空取消分组" />
        </label>
        <label>负责人
          <input className={field} name="owner" defaultValue={asset.owner} maxLength={80} />
        </label>
        <label>整机累计运行小时
          <input className={field} {...meter} min={asset.hours ?? 0}
            defaultValue={asset.hours ?? ""} placeholder="留空保留已有读数" />
        </label>
      </div>
      {save.error && <p role="alert">{errorText(save.error)}</p>}
      <div className="flex gap-2">
        <Button type="submit" variant="primary" disabled={save.isPending}>保存档案</Button>
        <Button type="button" disabled={save.isPending} onClick={() => {
          save.reset();
          edit(false);
        }}>取消</Button>
      </div>
    </form>
  );
}

function CycleEditor({ device, cycle, orders, close }: {
  device: Device; cycle?: Cycle; orders: ClosedOrder[]; close: () => void;
}) {
  const [action, change] = useState<Action>("reading");
  const [confirmed, confirm] = useState(false);
  const ending = !!cycle && action !== "reading";
  const cache = useQueryClient();
  const save = useMutation({
    mutationFn: async (data: FormData) => {
      const time = read(data, "at");
      const measurement = {
        at: time ? new Date(time).getTime() / 1000 : null,
        hours: Number(read(data, "hours")),
        note: read(data, "note"),
      };
      const path = base(device.id) + "/cycles";
      if (!cycle) {
        const component = read(data, "component");
        if (!/^[a-zA-Z0-9_-]+(\.[a-zA-Z0-9_-]+)+$/.test(component))
          throw Error("请填入完整部件标识，例如 joint_motor.front_left_hip。");
        return post(path, { ...measurement, component, serial: read(data, "serial") });
      }
      if (ending && (!confirmed || !measurement.note)) throw Error("结束周期前请确认原因与读数。");
      return post(path + "/" + cycle.id, {
        ...measurement,
        revision: cycle.revision,
        action,
        order_id: read(data, "order"),
        replacement: read(data, "replacement"),
      });
    },
    onSuccess: async () => {
      await Promise.all([
        cache.invalidateQueries({ queryKey: ["fleet", "cycles", device.id] }),
        cache.invalidateQueries({ queryKey: ["fleet", "assets"] }),
        cache.invalidateQueries({ queryKey: ["fleet", "prognostics"] }),
      ]);
      close();
    },
  });
  return (
    <form className="space-y-3 rounded-lg border border-rule p-3" onSubmit={e => {
      e.preventDefault();
      save.mutate(new FormData(e.currentTarget));
    }}>
      <h3 className="break-all font-semibold">
        {cycle ? componentName(cycle.component) + " · " + (cycle.serial || cycle.id) : "登记安装"}
      </h3>
      <fieldset className="space-y-3" disabled={save.isPending} onChange={() => confirm(false)}>
        <div className={layout}>
          {cycle ? (
            <label>操作
              <select className={field} value={action} onChange={e => {
                change(e.target.value as Action);
                save.reset();
              }}>
                {(["reading", "failure", "preventive", "retired"] as const).map(k =>
                  <option key={k} value={k}>{labels[k]}</option>)}
              </select>
            </label>
          ) : (
            <>
              <label>部位标识
                <input className={field} name="component" required list="cycle-joints" maxLength={120}
                  placeholder="选择或输入遥测部件编号" />
                <datalist id="cycle-joints">
                  {joints.map(k => <option key={k} value={k}>{componentName(k)}</option>)}
                </datalist>
              </label>
              <label>部件序列号
                <input className={field} name="serial" maxLength={100} placeholder="未知可留空" />
              </label>
            </>
          )}
          <label>{cycle ? "部件累计运行小时" : "安装时已有运行小时"}
            <input className={field} {...meter} required min={cycle?.hours ?? 0}
              defaultValue={cycle?.hours ?? ""} placeholder="全新件填 0" />
          </label>
          <label>{cycle ? "发生时间" : "安装时间"} · 本地
            <input className={field} name="at" type="datetime-local" step="1" />
            <span className="text-xs text-ink-muted">留空使用保存时间</span>
          </label>
          {ending && cycle && (
            <label>关联已复检工单（可选）
              <input className={field} name="order" list="cycle-orders"
                maxLength={64} placeholder="工单编号" />
              <datalist id="cycle-orders">
                {orders.filter(o => o.component === cycle.component).map(o => (
                  <option key={o.id} value={o.id}>{o.title}
                    {o.failure_hours == null ? "" : " · 失效 " + o.failure_hours + " h"}
                  </option>
                ))}
              </datalist>
            </label>
          )}
          {ending && action !== "retired" && (
            <label>同时安装的全新件编号
              <input className={field} name="replacement" maxLength={100}
                placeholder="留空仅结束旧周期" />
            </label>
          )}
        </div>
        <label className="block">{ending ? "结束依据" : "记录说明（可选）"}
          <input className={field} name="note" required={ending} maxLength={1000}
            placeholder={ending ? "请写明失效现象、换件原因或退役依据" : "读数来源或维护记录"} />
        </label>
      </fieldset>
      {ending && (
        <label className="block">
          <input type="checkbox" checked={confirmed} disabled={save.isPending}
            onChange={e => confirm(e.target.checked)} required /> 已核对结束原因和读数。
          结束后记录不可修改，若填入新件编号将同时开启 0 小时的新周期。
        </label>
      )}
      {save.error && <p role="alert">{errorText(save.error)}</p>}
      <div className="flex gap-2">
        <Button type="submit" disabled={save.isPending || (ending && !confirmed)}
          variant={ending ? "danger" : "primary"}>
          {cycle ? labels[action] : "保存安装记录"}
        </Button>
        <Button type="button" disabled={save.isPending} onClick={close}>取消</Button>
      </div>
    </form>
  );
}

function CycleRecord({ cycle: c, edit }: { cycle: Cycle; edit?: () => void }) {
  return (
    <article className="space-y-2 break-all border-t border-rule pt-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <strong>{componentName(c.component)} · {c.serial || "未填序列号"}</strong>
        <div className="flex items-center gap-3">
          <span>{labels[c.outcome]} · {c.hours} h</span>
          {edit && <Button size="sm" onClick={edit}>记录工时或换件</Button>}
        </div>
      </div>
      <p className="text-xs text-ink-muted">
        {stamp(c.installed)} 至 {c.ended == null ? "当前" : stamp(c.ended)} · {c.component}
      </p>
      <details>
        <summary className="cursor-pointer">使用记录 · {c.history.length} 条</summary>
        <p>周期编号 {c.id}</p>
        {c.history.map((r, i) => (
          <p key={i}>{stamp(r.at)} · {labels[r.action]} · {r.hours} h {r.note}</p>
        ))}
        {c.order_id && <Link className={link} href={{
          pathname: "/maintenance", query: { order_id: c.order_id },
        }}>关联维修工单 {c.order_id} →</Link>}
        {c.next_cycle_id && <p>后续周期 {c.next_cycle_id}</p>}
      </details>
    </article>
  );
}

export function DeviceLifecycle({ device }: { device: Device }) {
  return <Lifecycle key={device.id} device={device} />;
}

function Lifecycle({ device }: { device: Device }) {
  const [offset, move] = useState(0);
  const [editing, select] = useState<Cycle | "new">();
  const records = useQuery({
    queryKey: ["fleet", "cycles", device.id, offset],
    queryFn: () => get<RecordPage>(base(device.id) + "/cycles", { offset }),
    refetchOnWindowFocus: false,
  });
  const data = records.data;
  return (
    <section id="lifecycle" className={card + " scroll-mt-20"}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-base font-semibold">设备档案与部件使用周期</h2>
        <Link className={link} href={{ pathname: "/assets" }}>设备分组 →</Link>
      </div>
      {records.isLoading && <p>正在读取档案…</p>}
      {records.error && <p role="alert">{errorText(records.error)}</p>}
      {data && <>
        <AssetEditor key={data.asset.revision} id={device.id} asset={data.asset} />
        <p className="text-xs text-ink-muted">
          运行小时来自人工登记。按实际部件编号录入，只将已确认的物理失效计为故障。
          预防性更换、退役和仍在用的部件保留已观测时长。
        </p>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="font-semibold">在用部件 · {data.active.length}</h3>
          {!editing && <Button size="sm" onClick={() => select("new")}>登记安装</Button>}
        </div>
        {editing && <CycleEditor device={device} cycle={editing === "new" ? undefined : editing}
          orders={data.orders} close={() => select(undefined)} />}
        {data.active.length === 0 && <p>尚无在用部件，请先登记安装时间和起始工时。</p>}
        {data.active.map(c => <CycleRecord key={c.id} cycle={c}
          edit={editing ? undefined : () => select(c)} />)}
        <h3 className="font-semibold">已结束周期 · {data.total}</h3>
        {data.items.map(c => <CycleRecord key={c.id} cycle={c} />)}
        {(data.total > 20 || offset > 0) && (
          <div className="flex gap-3">
            <Button disabled={!offset} onClick={() => move(offset - 20)}>上一页</Button>
            <Button disabled={offset + 20 >= data.total} onClick={() => move(offset + 20)}>下一页</Button>
          </div>
        )}
      </>}
      <button className={link} onClick={() => { select(undefined); void records.refetch(); }}>
        重新读取档案
      </button>
    </section>
  );
}
