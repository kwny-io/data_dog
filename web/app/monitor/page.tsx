"use client";

import { PageHeading, QuietState, StatGrid, ViewTabs } from "@/components/Workspace";
import { ConsoleIcon } from "@/components/ConsoleIcon";
import { useFleetOverview } from "@/components/FleetSummary";
import Link from "next/link";
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/primitives";
import { WarningResponse } from "@/components/WarningResponse";
import { FleetOperations } from "@/components/FleetOperations";
import { FleetRisk } from "@/components/FleetRisk";
import { componentName } from "@/lib/vocabulary";
import {
  card, detail, environment, field, get, link, post, stamp,
  type Device, type FleetWarning, type Monitor, type NodeInfo, type Page,
} from "@/lib/fleet";

const status = { active: "持续中", recovered: "已恢复", historical: "历史记录" };
const metric: Record<string, [string, string]> = {
  temperature: ["温度", "°C"], current: ["电流", "A"], torque: ["扭矩", "N·m"],
};
type DeviceState = { device: Device; monitor: Monitor };
const number = (v: number) => v.toLocaleString("zh-CN", { maximumFractionDigits: 2 });
const bytes = (size: number) => number(size / 1024 / 1024) + " MiB";

function Pager({ total, offset, move }: {
  total: number; offset: number; move: (v: number) => void;
}) {
  return (
    <div className="flex items-center gap-3 text-xs">
      <span>共 {total} 条</span>
      {(offset > 0 || total > 25) && <>
        <Button size="sm" disabled={!offset} onClick={() => move(offset - 25)}>上一页</Button>
        <span>第 {offset / 25 + 1} 页</span>
        <Button size="sm" disabled={offset + 25 >= total} onClick={() => move(offset + 25)}>下一页</Button>
      </>}
    </div>
  );
}

function Quality({ source, focus }: { source: string; focus: (id: string) => void }) {
  const [offset, move] = useState(0);
  const query = useQuery({
    queryKey: ["fleet", "quality", source, offset],
    queryFn: () => get<Page<DeviceState>>("/monitor", { source, offset, limit: 25 }),
    refetchInterval: 10000,
  });
  return (
    <section className={card}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-base font-semibold">数据质量与整机健康</h2>
        <Pager total={query.data?.total ?? 0} offset={offset} move={move} />
      </div>
      <p className="text-xs text-ink-muted">
        覆盖率按最后采样前 5 秒内有读数的关节计算。整机分受最差指标和未恢复风险限制。
        任一关节或已配置的指标缺失时暂不评分。文件来源仅展示历史状态。
      </p>
      {query.isLoading && <p>正在读取设备状态…</p>}
      {query.error && <p role="alert">{query.error.message}</p>}
      {query.data?.total === 0 && <QuietState icon="device"><Link className={link} href="/devices">暂无设备，前往接入 →</Link></QuietState>}
      {query.data?.items.map(({ device: d, monitor: m }) => {
        const q = m.quality;
        return (
          <article className="space-y-2 border-t border-rule pt-3" key={d.id}>
            <div className="grid items-center gap-3 md:grid-cols-[2fr_1fr_1fr_1fr_auto]">
              <div className="min-w-0 break-all">
                <Link className={link} href={detail(d.id)}>{d.name || d.serial} · {environment(d)} →</Link>
                <div className="text-xs text-ink-muted">{d.channel.toUpperCase()} · {
                  !d.enabled ? "暂停" : q.replayed ? "回放或补传" : q.fresh ? "近期有采样" : "等待新鲜采样"
                }</div>
              </div>
              <div><p className="text-xs text-ink-muted">{d.channel === "file" ? "整机健康 · 回放" : "整机健康"}</p>
                <strong className={m.level === "urgent" ? "text-red-600" : ""}>
                  {m.score == null ? "暂无评分" : m.score + " / 100"}
                </strong>
              </div>
              <div><p className="text-xs text-ink-muted">关节覆盖</p>{q.components}/12 · {q.coverage}%</div>
              <div><p className="text-xs text-ink-muted">单关节采样中位频率</p>
                {q.hz == null ? "样本不足" : number(q.hz) + " Hz"}</div>
              <Button size="sm" onClick={() => focus(d.id)}>预警记录 · 持续 {m.active}</Button>
            </div>
            <p className="text-xs text-ink-muted">
              采样 {q.last_event == null ? "—" : stamp(q.last_event)} · 接收 {q.last_receive == null ? "—" : stamp(q.last_receive)}
            </p>
            {!!q.issues.length && <p className="text-xs">{q.issues.join(" · ")}</p>}
            {!!q.missing.length && <details className="text-xs">
              <summary className="cursor-pointer">查看未覆盖的关节</summary>
              <p className="pt-2">{q.missing.map(k => componentName(k)).join("、")}</p>
            </details>}
          </article>
        );
      })}
    </section>
  );
}

function Inbox({ source, selected, reset }: {
  source: string; selected: string; reset: () => void;
}) {
  const [state, setState] = useState("");
  const [unread, filter] = useState(false);
  const [linked, remember] = useState("");
  const [offset, move] = useState(0);
  const cache = useQueryClient();
  const query = useQuery({
    queryKey: ["fleet", "warnings", source, selected, state, unread, offset],
    queryFn: () => get<Page<FleetWarning>>("/warnings", {
      source, device_id: selected, state, unread: String(unread), offset, limit: 25,
    }),
    refetchInterval: 5000,
  });
  const ack = useMutation({
    mutationFn: (id: string) => post("/warnings/" + id + "/ack", {}),
    onSuccess: () => {
      if (unread && query.data?.items.length === 1 && offset) move(offset - 25);
      void cache.invalidateQueries({ queryKey: ["fleet", "warnings"] });
      void cache.invalidateQueries({ queryKey: ["fleet", "overview"] });
    },
  });
  return (
    <section className={card + " scroll-mt-24"} id="warnings">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-base font-semibold">预警收件箱</h2>
        <Pager total={query.data?.total ?? 0} offset={offset} move={move} />
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <label>预警状态
          <select className={field} value={state} onChange={e => { setState(e.target.value); move(0); }}>
            <option value="">全部状态</option>
            {Object.entries(status).map(([key, title]) => <option key={key} value={key}>{title}</option>)}
          </select>
        </label>
        <label><input type="checkbox" checked={unread} onChange={e => { filter(e.target.checked); move(0); }} /> 仅未读</label>
        {selected && <button className={link + " break-all"} onClick={reset}>清除设备筛选 · {selected} ×</button>}
      </div>
      <p className="text-xs text-ink-muted">
        同一部件同一指标的趋势预警恢复后，60 秒内的重复提醒合并，最长 5 分钟。越线或风险升级会立即提醒。已阅对当前租户生效，不会关闭故障。
      </p>
      {query.error && <p role="alert">{query.error.message}</p>}
      {ack.error && <p role="alert">{ack.error.message}</p>}
      {linked && <p role="status" className="text-sm">
        已关联工单并将预警标为已阅。{" "}
        <Link className={link} href={{ pathname: "/maintenance", query: { order_id: linked } }}>
          查看工单 →
        </Link>
      </p>}
      {query.isLoading && <p>正在读取预警…</p>}
      {query.data?.total === 0 && <QuietState icon="alert">此筛选范围内没有预警。</QuietState>}
      {query.data?.items.map(w => {
        const [name, unit] = metric[w.signal] ?? [w.signal, ""];
        return (
          <article key={w.id} className="space-y-2 break-words border-t border-rule pt-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="break-all">
                <Link href={detail(w.device_id)} className={link}>{w.device_id} →</Link> · {componentName(w.component)}
              </span>
              <span className={w.level === "urgent" && w.state === "active" ? "font-semibold text-red-600" : ""}>
                {w.grouped && "重复提醒已合并 · "}{w.replayed && "历史采样 · "}{status[w.state]} · {w.level === "urgent" ? "优先复核" : "需关注"}
              </span>
            </div>
            <p>{w.reason} · {name}峰值 {number(w.peak)} / 阈值 {number(w.limit)} {unit} · {w.count} 次触发</p>
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <span>{stamp(w.start)} 至 {stamp(w.last)}{w.recovered ? " · 恢复于 " + stamp(w.recovered) : ""}</span>
              <Link className={link} href={{
                pathname: detail(w.device_id),
                query: { at: w.start, component: w.component },
              }}>回放触发前后各 30 秒 →</Link>
              {w.acknowledged ? <span>已阅 {stamp(w.acknowledged)}</span> :
                <Button size="sm" disabled={ack.isPending} onClick={() => ack.mutate(w.id)}>标为已阅</Button>}
            </div>
            <details className="text-xs text-ink-muted">
              <summary className="cursor-pointer">峰值证据</summary>
              <code className="break-all">{w.peak_event}</code>
            </details>
            <WarningResponse warning={w} onLinked={id => {
              remember(id);
              if (unread && query.data?.items.length === 1 && offset) move(offset - 25);
            }} />
          </article>
        );
      })}
    </section>
  );
}

function Backlog() {
  const nodes = useQuery({
    queryKey: ["fleet", "nodes"],
    queryFn: () => get<{ items: NodeInfo[] }>("/nodes"),
    refetchInterval: 10000,
  });
  return (
    <section className={card}>
      <h2 className="text-base font-semibold">采集节点与离线缓存</h2>
      <p className="text-ink-muted text-xs">
        按节点最近一次心跳显示。离线时数据可能已变化。
      </p>
      {nodes.error && <p role="alert">{nodes.error.message}</p>}
      {nodes.data?.items.length === 0 && (
        <p>尚未收到节点心跳。文件和 HTTP 可直接写入。</p>
      )}
      {nodes.data?.items.map((n) => (
        <article key={n.id} className="border-rule space-y-1 border-t pt-3 break-all">
          <strong>
            {n.id} · {n.online ? "在线" : "离线"}
          </strong>{" "}
          · {stamp(n.heartbeat)}
          {n.backlog == null ? (
            <p>此心跳未提供缓存信息。</p>
          ) : (
            <p>
              待补传 {n.backlog} 条 · {bytes(n.backlog_bytes ?? 0)} · 已补传{" "}
              {n.replayed ?? 0} 条 · 隔离 {n.quarantined ?? 0} 条 · 丢弃{" "}
              {n.dropped ?? 0} 条
            </p>
          )}
          {!!n.oldest_pending && <p>最早积压于 {stamp(n.oldest_pending)}</p>}
          {!!n.waiting_for_lease?.length && (
            <p>等待重新取得采集租约 · {n.waiting_for_lease.join("、")}</p>
          )}
          {Object.entries(n.errors ?? {}).map(([k, e]) => (
            <p key={k}>
              {k} · {e}
            </p>
          ))}
        </article>
      ))}
    </section>
  );
}

export default function MonitorPage() {
  const [source, setSource] = useState("");
  const [selected, select] = useState("");
  function focus(id: string) {
    select(id);
    document.getElementById("warnings")?.scrollIntoView({ behavior: "smooth" });
  }
  const { data: fleet } = useFleetOverview();
  return (
    <div>
      <PageHeading icon="monitor" title="监测中心" hint="跟踪整机风险、数据质量和预警处理进度">
        <Link href="/devices" className="dd-secondary">
          <ConsoleIcon name="device" />
          设备管理
        </Link>
        <button
          className="dd-primary"
          type="button"
          onClick={() => document.getElementById("warnings")?.scrollIntoView()}
        >
          <ConsoleIcon name="alert" />
          预警收件箱
        </button>
      </PageHeading>
      <ViewTabs
        label="监测来源"
        items={[
          ["", "全部来源"],
          ["simulation", "仿真"],
          ["live", "真机"],
        ]}
        active={source}
        onChange={(key) => {
          setSource(key);
          select("");
        }}
      />
      <div className="dd-overview">
        {!source && (
        <StatGrid motifs={["scope", "flux", "prism", "signal"]}
            cards={[
              ["alert", "未读预警", fleet?.unread, "全部来源"],
              ["monitor", "紧急预警", fleet?.unread_urgent, "持续触发且未读"],
              ["device", "真机高风险", fleet?.live_urgent, "非文件来源 · 持续且未读"],
              ["time", "在线节点", fleet?.nodes, "近 30 秒收到心跳"],
            ]}
          />
        )}
        <div className={source ? "dd-overview" : "dd-pair"}>
          {source !== "live" && <FleetRisk source="simulation" focus={focus} />}
          {source !== "simulation" && <FleetRisk source="live" focus={focus} />}
        </div>
        <Quality key={source} source={source} focus={focus} />
        <Inbox
          key={source + selected}
          source={source}
          selected={selected}
          reset={() => select("")}
        />
        <Backlog />
        <FleetOperations />
      </div>
    </div>
  );
}
