"use client";

import Link from "next/link";
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { field, get, link, post, stamp, type FleetWarning, type Order } from "@/lib/fleet";
import { Button } from "./ui/primitives";
import { ApiError } from "@/lib/api/client";

type Review = {
  warning: FleetWarning;
  options: { id: string; at: string; summary: string; revision: number }[];
  order: Order | null;
  blocked: string;
  alert_revision: number | null;
  deliveries: { level: number; channel: string; attempts: number; status: string; error: boolean }[];
};
const notices: Record<string, string> = {
  sending: "派发中，若长时间未更新请核对渠道",
  sent: "渠道已接受，签收情况见台账",
  unknown: "结果不明，请人工核对渠道",
  no_oncall: "当前无人值班，未发送",
  no_alert: "关联告警已失效",
  disabled: "通知已停用",
  failed: "派发失败，请核对台账",
};
const statuses: Record<string, string> = {
  pending: "待确认", acked: "已停止升级", failed: "升级失败", escalated: "本级已结束",
};

type Props = { warning: FleetWarning; onLinked: (id: string) => void };

function ReviewPanel({ warning, onLinked }: Props) {
  const base = "/warnings/" + encodeURIComponent(warning.id);
  const cache = useQueryClient();
  const [selection, choose] = useState("");
  const [note, describe] = useState("");
  const [confirmed, confirm] = useState("");
  const query = useQuery({
    queryKey: ["fleet", "review", warning.id, warning.peak_event, warning.order_id ?? ""],
    queryFn: () => get<Review>(base + "/review"),
    refetchInterval: 15000,
  });
  const data = query.data;
  const order = data?.order;
  const selected = data?.options.find(o => o.id + "/" + o.revision === selection);
  const confirmation = [order?.id, order?.event_id, data?.alert_revision, warning.peak_event].join("/");
  const action = useMutation({
    mutationFn: async (kind: "order" | "notify") => {
      if (kind === "order") {
        if (!data || (selection && !selected)) throw new Error("请重新核对告警版本");
        const result = await post<{ order: Order }>(base + "/order", {
          note: note.trim(), peak_event: warning.peak_event,
          event_id: selected?.id ?? "", alert_revision: selected?.revision ?? null,
        });
        onLinked(result.order.id);
        return;
      }
      if (!order || !data || data.blocked || confirmed !== confirmation) {
        throw new Error("请重新确认派发对象");
      }
      await post(base + "/notify", {
        confirm: true, order_id: order.id, event_id: order.event_id, alert_revision: data.alert_revision,
        peak_event: warning.peak_event,
      });
    },
    onSettled: async () => {
      confirm("");
      await cache.invalidateQueries({ queryKey: ["fleet"] });
    },
  });
  const stale = data && (data.warning.peak_event !== warning.peak_event ||
    data.warning.level !== warning.level || data.warning.state !== warning.state);
  return (
    <div className="mt-2 space-y-2 text-sm">
      {query.isLoading && <p>正在读取关联记录…</p>}
      {query.error && <p role="alert">{query.error.message}</p>}
      {action.error && <p role="alert">{action.error instanceof ApiError &&
        typeof action.error.detail === "string" ? action.error.detail : action.error.message}</p>}
      {stale && <p role="alert">预警状态或峰值已变化，请刷新后再核对。</p>}
      {data && !order && <>
        <p className="text-xs text-ink-muted">
          候选仅包含同设备同部件、触发区间前后 5 分钟内已确认或已升级的告警。请核实是否同一故障。
          提交将标为已阅，优先复用未关闭的工单。独立工单无法从这里补挂告警。
        </p>
        <select className={field} aria-label="关联告警" value={selection} onChange={e => choose(e.target.value)}>
          <option value="">独立工单，不关联告警</option>
          {selection && !selected && <option value={selection} disabled>告警已变化，请重新选择</option>}
          {data.options.map(o => <option key={o.id} value={o.id + "/" + o.revision}>
            {o.at} · {o.summary} · {o.id}
          </option>)}
        </select>
        <textarea className={field} maxLength={300} value={note} aria-label="复核说明"
          placeholder="填写复核依据和维修建议" onChange={e => describe(e.target.value)} />
        <Button size="sm" disabled={action.isPending || !!query.error || !!stale || !note.trim() || (!!selection && !selected)}
          onClick={() => action.mutate("order")}>确认并关联维修工单</Button>
      </>}
      {data && order && <>
        <Link className={link} href={{ pathname: "/maintenance", query: { order_id: order.id } }}>
          {order.title} · 查看工单 →
        </Link>
        <p className="break-all">{order.event_id ? "关联告警 " + order.event_id : "独立工单"}</p>
        {order.notice && <p role="status">{stamp(order.notice.at)} · {notices[order.notice.state] ?? order.notice.state}</p>}
        {data.deliveries.map(d => <p key={d.level}>
          第 {d.level} 级 · {d.channel} · 尝试 {d.attempts} 次 · {statuses[d.status] ?? d.status}
          {d.error && " · 有异常记录"}
        </p>)}
        {data.blocked ? <p className="text-xs text-ink-muted">{data.blocked}</p> :
          <div className="flex flex-wrap items-center gap-3">
            <label><input type="checkbox" checked={confirmed === confirmation}
              onChange={e => confirm(e.target.checked ? confirmation : "")} />
              确认将关联告警发送到当前外部值班渠道，超时后可能升级</label>
            <Button size="sm" disabled={!!query.error || !!stale || action.isPending || confirmed !== confirmation}
              onClick={() => action.mutate("notify")}>通知值班人</Button>
          </div>}
      </>}
      <button type="button" className={link} onClick={() => void cache.invalidateQueries({ queryKey: ["fleet"] })}>
        刷新记录
      </button>
    </div>
  );
}

export function WarningResponse({ warning, onLinked }: Props) {
  const [open, toggle] = useState(false);
  return (
    <details onToggle={e => toggle(e.currentTarget.open)}>
      <summary className={"cursor-pointer text-sm " + link}>
        {warning.order_id ? "关联工单与通知台账" : "复核并转维修工单"}
      </summary>
      {open && <ReviewPanel warning={warning} onLinked={onLinked} />}
    </details>
  );
}
