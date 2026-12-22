"use client";
import { Suspense, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/primitives";
import { componentName } from "@/lib/vocabulary";
import {
  card,
  detail,
  field,
  get,
  link,
  post,
  stamp,
  type Page,
  type Order,
} from "@/lib/fleet";

const states = {
  open: "待派工",
  assigned: "维修中",
  review: "待复检",
  closed: "已关闭",
};
const labels: Record<string, string> = {
  create: "建单",
  warning: "关联预警",
  assign: "派工",
  repair: "提交复检",
  pass: "复检通过",
  return: "退回维修",
};
function Ticket({ item }: { item: Order }) {
  const [note, describe] = useState("");
  const [owner, assign] = useState("");
  const [hours, record] = useState("");
  const cache = useQueryClient();
  const change = useMutation({
    mutationFn: (action: string) =>
      post("/orders/" + item.id, {
        revision: item.revision,
        action,
        note: note.trim(),
        owner: owner.trim(),
        failure_hours: action === "repair" && hours ? +hours : null,
      }),
    onSuccess: async () => {
      await Promise.all(
        ["fleet", "alerts", "summary", "feedback"].map((k) =>
          cache.invalidateQueries({ queryKey: [k] }),
        ),
      );
    },
  });
  return (
    <article className={card}>
      <div className="flex flex-wrap justify-between gap-3">
        <h2 className="font-semibold">
          {item.urgent && "紧急 · "}
          {item.title}
        </h2>
        <strong>{states[item.state]}</strong>
      </div>
      <p className="break-all">
        {item.device_id.startsWith("fleet.") ? (
          <Link className={link} href={detail(item.device_id)}>
            {item.device_id}
          </Link>
        ) : (
          item.device_id
        )}{" "}
        · {componentName(item.component)} · {item.owner || "未分派"} · 计划{" "}
        {stamp(item.due)}
      </p>
      <details>
        <summary className="cursor-pointer">
          处理记录 · {item.history.length} 步
        </summary>
        <p className="break-all">
          工单 {item.id} {item.event_id && " · 告警 " + item.event_id}
        </p>
        {item.history.map((e, i) => (
          <p key={i} className="break-all">
            {stamp(e.at)} · {labels[e.action]} {e.owner} · {e.note}
            {e.warning_id && e.start != null && <>
              {" · "}<Link className={link} href={{
                pathname: detail(item.device_id), query: { at: e.start, component: item.component },
              }}>回放预警起点 →</Link>
              <span className="block text-xs text-ink-muted">
                {e.signal} 峰值 {e.peak} · 证据 {e.peak_event} · 预警 {e.warning_id}
              </span>
            </>}
          </p>
        ))}
      </details>
      {item.state !== "closed" && (
        <div className="space-y-2">
          {item.state === "open" && (
            <input
              className={field}
              value={owner}
              placeholder="负责人"
              maxLength={80}
              onChange={(e) => assign(e.target.value)}
            />
          )}
          {item.state === "assigned" && (
            <input
              className={field}
              type="number"
              min="0"
              max="10000000"
              placeholder="仅在确认实际失效时填写部件累计运行小时数，预防性维修留空"
              value={hours}
              onChange={(e) => record(e.target.value)}
            />
          )}
          <textarea
            className={field}
            value={note}
            maxLength={2000}
            placeholder={
              item.state === "review"
                ? "复检结果与依据"
                : item.state === "assigned"
                  ? "维修措施与更换记录"
                  : "派工说明"
            }
            onChange={(e) => describe(e.target.value)}
          />
          <div className="flex gap-3">
            {{ open: ["assign"], assigned: ["repair"], review: ["pass", "return"] }[
              item.state
            ].map((action) => (
              <Button
                key={action}
                disabled={
                  !note.trim() ||
                  change.isPending ||
                  (action === "assign" && !owner.trim())
                }
                onClick={() => change.mutate(action)}
              >
                {labels[action]}
              </Button>
            ))}
          </div>
          {change.error && <p role="alert">{change.error.message}</p>}
        </div>
      )}
    </article>
  );
}
function Orders() {
  const params = useSearchParams();
  const device_id = params.get("device") || "",
    event_id = params.get("event") || "",
    order_id = params.get("order_id") || "";
  const [offset, page] = useState(0);
  const result = useQuery({
    queryKey: ["fleet", "orders", device_id, event_id, offset, order_id],
    queryFn: () =>
      get<Page<Order>>("/orders", { device_id, event_id, order_id, limit: 25, offset }),
    refetchInterval: 15000,
  });
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-semibold">
          维修工单 · {result.data?.total ?? "—"}
        </h1>
        {(device_id || event_id || order_id) && (
          <Link href="/maintenance" className={link} onClick={() => page(0)}>
            查看全部工单
          </Link>
        )}
      </div>
      <p className="text-sm">
        从{" "}
        <Link href="/alerts" className={link}>
          已确认告警
        </Link>{" "}
        或{" "}
        <Link className={link} href={{ pathname: "/monitor" }}>
          设备预警
        </Link>{" "}
        建单。复检通过后自动关闭关联告警并记录维修反馈。
      </p>
      {result.error?.message}
      {result.isLoading && "正在读取…"}
      {result.data?.total === 0 && <p>暂无工单</p>}
      {result.data?.items.map((o) => (
        <Ticket key={o.id + o.revision} item={o} />
      ))}
      <div className="flex gap-4">
        {offset > 0 && <Button onClick={() => page(offset - 25)}>上一页</Button>}
        {offset + 25 < (result.data?.total ?? 0) && (
          <Button onClick={() => page(offset + 25)}>下一页</Button>
        )}
      </div>
    </div>
  );
}
export default function MaintenancePage() {
  return (
    <Suspense fallback="正在读取…">
      <Orders />
    </Suspense>
  );
}
