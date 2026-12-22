"use client";

import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/primitives";
import { card, field, get, post, stamp } from "@/lib/fleet";

type Warnings = { active: number; urgent: number; unacknowledged: number };
type Queue = Warnings & {
  collector_image?: string;
  collector_version?: string;
  mirror?: { state: string; last_success: number; bytes: number; failures: number } | null;
  handoff?: { from: string; state: string; copied: number; skipped: number } | null;
  id: string;
  online: boolean;
  heartbeat: number;
  backlog: number;
  backlog_bytes: number;
  quarantined: number;
  oldest_age_s: number | null;
  used_bytes: number;
  limit_bytes: number;
  alerts: string[];
};
type Overview = Warnings & {
  tenant: string;
  at: number;
  unassigned: number;
  backlog: number;
  quarantined: number;
  nodes: Queue[];
};
type Preview = {
  tenant: string;
  source: "simulation" | "live";
  keep_days: number;
  batch_size: number;
  cutoff: number;
  issued: number;
  expires: number;
  eligible: number;
  count: number;
  devices: number;
  first: number | null;
  last: number | null;
  snapshot: string;
};

function size(bytes: number) {
  return bytes < 1024 ? bytes + " B" : bytes < 1048576
    ? (bytes / 1024).toFixed(1) + " KiB" : (bytes / 1048576).toFixed(1) + " MiB";
}

const transferStates: Record<string, string> = {
  stale: "备份时间异常或已过期",
  waiting: "等待设备租约", source_online: "源队列仍在线", unavailable: "源队列不可用",
  copying: "正在交接", capacity: "等待缓存空间", idle: "本轮无需复制", same_node: "源与目标相同",
};

const mirrorStates: Record<string, string> = {
  waiting: "等待首次备份", copying: "正在复制", ready: "已就绪", failed: "失败", conflict: "节点冲突",
};

function QueueList({ data }: { data: Overview }) {
  const [alertsOnly, setAlertsOnly] = useState(false);
  const nodes = data.nodes.filter(n => !alertsOnly || n.alerts.length);
  const images = new Set(data.nodes.filter(n => n.online && n.collector_image)
    .map(n => n.collector_image));
  return (
    <>
      <p className="break-all text-xs text-ink-muted">
        租户 {data.tenant} · {stamp(data.at)} · 同一队列取最新心跳，离线节点保留最后上报值。
      </p>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
        {[
          ["待发送", data.backlog], ["已隔离", data.quarantined],
          ["持续预警", data.active], ["紧急", data.urgent], ["待确认", data.unacknowledged],
        ].map(([label, value]) => (
          <div key={label}><p className="text-xs text-ink-muted">{label}</p>
            <strong className="text-lg tabular-nums">{value}</strong></div>
        ))}
      </div>
      {images.size > 1 && <p className="text-amber-600" role="status">
        在线节点存在 {images.size} 个镜像版本，请核对滚动部署进度与积压变化。
      </p>}
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
        <p>按当前租约归属，另有 {data.unassigned} 条持续预警暂未分配。</p>
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={alertsOnly} onChange={e => setAlertsOnly(e.target.checked)} />
          仅显示队列或采集告警
        </label>
      </div>
      {!nodes.length && <p>{data.nodes.length ? "当前没有匹配的节点" : "暂无节点心跳"}</p>}
      {nodes.map(n => (
        <article key={n.id} className="space-y-2 border-t border-rule pt-3">
          <div className="grid items-center gap-3 md:grid-cols-[1.4fr_1fr_1fr_1fr]">
            <div className="min-w-0 break-all"><strong>{n.id}</strong>
              <p className="text-xs text-ink-muted">{n.online ? "在线" : "离线"} · {stamp(n.heartbeat)}</p>
              <p className="text-xs text-ink-muted">程序 {n.collector_version || "未知"} · {n.collector_image || "未上报镜像"}</p>
            </div>
            <div>待发送 {n.backlog} · 隔离 {n.quarantined}
              <p className="text-xs text-ink-muted">{size(n.backlog_bytes)}
                {n.oldest_age_s != null && " · 最久等待 " + n.oldest_age_s + " 秒"}</p>
            </div>
            <div>队列存储
              <p className="text-xs text-ink-muted">{n.limit_bytes
                ? size(n.used_bytes) + " / " + size(n.limit_bytes) : "未上报容量"}</p>
            </div>
            <div>持续预警 {n.active}
              <p className="text-xs text-ink-muted">紧急 {n.urgent} · 待确认 {n.unacknowledged}</p>
            </div>
          </div>
          {n.mirror && <p className="break-all text-xs">
            队列备份 · {mirrorStates[n.mirror.state] ?? "状态未知"} · {n.mirror.last_success
              ? "上次成功 " + stamp(n.mirror.last_success) + " · " + size(n.mirror.bytes)
              : "暂无成功记录"} · 累计失败 {n.mirror.failures} 次
          </p>}
          {n.handoff && <p className="break-all text-xs">
            旧队列 {n.handoff.from} · {transferStates[n.handoff.state] ?? n.handoff.state}
            {" · "}本次启动已复制 {n.handoff.copied} 条 · 跳过 {n.handoff.skipped} 条
          </p>}
          {!!n.alerts.length && <p className="text-xs text-critical">{n.alerts.join(" · ")}</p>}
        </article>
      ))}
    </>
  );
}

// Interpolate only typed policy values. Tenant names and secrets stay out of shell source.
function command(p: Preview) {
  const body = {
    source: p.source, keep_days: p.keep_days, batch_size: p.batch_size,
    issued: p.issued, snapshot: p.snapshot,
  };
  const encoded = JSON.stringify(body).replaceAll("'", "''");
  return `& {
  if (!$env:DD_WEB_API_BASE_URL -or !$env:DD_TENANT_ID -or !$env:DD_OPS_TOKEN) {
    throw 'Set DD_WEB_API_BASE_URL, DD_TENANT_ID and DD_OPS_TOKEN first.'
  }
  $headers = @{
    'X-Tenant-Id' = $env:DD_TENANT_ID
    'X-Confirm-Tenant' = (Read-Host 'Confirm tenant ID')
    'X-Ops-Token' = $env:DD_OPS_TOKEN
  }
  if ($env:DD_API_KEY) { $headers['X-API-Key'] = $env:DD_API_KEY }
  $body = ConvertFrom-Json -InputObject '${encoded}'
  $body | Add-Member -NotePropertyName confirm -NotePropertyValue (Read-Host 'Confirm purge phrase')
  $url = $env:DD_WEB_API_BASE_URL.TrimEnd('/') + '/v1/fleet/operations/retention/purge'
  Invoke-RestMethod -Method Post -Uri $url -Headers $headers -MaximumRedirection 0 -ContentType 'application/json' -Body (ConvertTo-Json -InputObject $body)
}`;
}

function Retention({ tenant, at }: { tenant: string; at: number }) {
  const [source, setSource] = useState("simulation");
  const [days, setDays] = useState("30");
  const [limit, setLimit] = useState("100");
  const [show, setShow] = useState(false);
  const preview = useMutation({
    mutationFn: () => post<Preview>("/operations/retention/preview", {
      source, keep_days: Number(days), batch_size: Number(limit),
    }),
  });
  function reset() {
    preview.reset();
    setShow(false);
  }
  const p = preview.data;
  return (
    <section className={card}>
      <h2 className="text-base font-semibold">分钟汇总保留策略</h2>
      <p className="text-xs text-ink-muted">
        单次清理仅影响所选来源的过期分钟汇总。保留原始遥测和预警记录。预览后仍需运维人员在本地确认执行。
      </p>
      <form onSubmit={event => {
        event.preventDefault();
        setShow(false);
        preview.mutate();
      }}>
        <fieldset disabled={preview.isPending} className="grid items-end gap-3 sm:grid-cols-4">
          <label>来源
            <select className={field} value={source} onChange={e => { reset(); setSource(e.target.value); }}>
              <option value="simulation">仿真</option><option value="live">真机</option>
            </select>
          </label>
          <label>保留天数
            <input required className={field} type="number" min={1} max={3650} value={days}
              onChange={e => { reset(); setDays(e.target.value); }} />
          </label>
          <label>本批上限
            <input required className={field} type="number" min={1} max={200} value={limit}
              onChange={e => { reset(); setLimit(e.target.value); }} />
          </label>
          <Button type="submit">{preview.isPending ? "查询中…" : "预览影响范围"}</Button>
        </fieldset>
      </form>
      {preview.error && <p role="alert">预览失败 · {preview.error.message}</p>}
      {p && p.tenant !== tenant && <p role="alert">当前租户已变更，请刷新页面。</p>}
      {p && p.tenant === tenant && (
        <div className="space-y-2 border-t border-rule pt-3">
          <p className="break-all">租户 {p.tenant} · {p.source === "live" ? "真机" : "仿真"} ·
            早于 {stamp(p.cutoff)} 的汇总共 {p.eligible} 条</p>
          {p.count > 0 && <>
            <p>本批 {p.count} 条，涉及 {p.devices} 台设备 · {stamp(p.first ?? 0)} 至 {stamp(p.last ?? 0)}</p>
            {at >= p.expires ? <p role="alert">预览已过期，请重新预览。</p> :
              <Button size="sm" type="button" onClick={() => setShow(!show)}>
                {show ? "收起命令" : "生成运维命令"}
              </Button>}
            {show && at < p.expires && <>
              <p className="text-critical">操作不可撤销。请确认租户和来源，并在 {stamp(p.expires)} 前完成。</p>
              <p className="text-xs">
                在授权 PowerShell 环境配置 DD_WEB_API_BASE_URL、DD_TENANT_ID、DD_OPS_TOKEN，
                如服务启用 API 鉴权还需 DD_API_KEY。运行命令后依次输入租户 ID 和确认短语
                <strong> PURGE {p.source} {p.count}</strong>。
              </p>
              <textarea aria-label="PowerShell 清理命令" readOnly value={command(p)} rows={10}
                onFocus={e => e.target.select()} className={field + " font-mono text-xs"} />
            </>}
          </>}
        </div>
      )}
    </section>
  );
}

export function FleetOperations() {
  const queues = useQuery({
    queryKey: ["fleet", "operations", "queues"],
    queryFn: () => get<Overview>("/operations/queues"),
    refetchInterval: 15000,
  });
  const data = queues.data;
  return (
    <>
      <section className={card}>
        <h2 className="text-base font-semibold">队列积压与节点告警</h2>
        {queues.isLoading && <p>正在读取队列…</p>}
        {queues.error && <p role="alert">队列状态更新失败 · {queues.error.message}</p>}
        {data && <QueueList data={data} />}
      </section>
      {data && <Retention key={data.tenant} tenant={data.tenant} at={data.at} />}
    </>
  );
}
