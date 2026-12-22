"use client";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { get, card, link } from "@/lib/fleet";
function useFleetOverview() {
  return useQuery({
    queryKey: ["fleet", "overview"],
    queryFn: () =>
      get<{
        live: number;
        simulation: number;
        recent: number;
        nodes: number;
        pending: number;
        review: number;
        urgent: number;
        unread: number;
        unread_urgent: number;
        live_urgent: number;
      }>("/overview"),
    refetchInterval: 15000,
    retry: false,
  });
}

export function WarningBadge() {
  const { data, isError } = useFleetOverview();
  if (isError || !data?.unread) return null;
  return (
    <Link href="/monitor" aria-live="polite"
      className={"rounded-md border px-2 py-1 text-xs tabular-nums " +
        (data.live_urgent ? "border-red-500 text-red-600" : "border-rule text-ink")}
      title={"未读预警 " + data.unread + " 条，真机持续高风险 " + data.live_urgent + " 条"}>
      <span className="hidden md:inline">{data.live_urgent ? "真机需复核 " : "未读预警 "}</span>
      <span className="md:hidden">预警 </span>
      {data.live_urgent || data.unread}
    </Link>
  );
}

export function FleetSummary() {
  const status = useFleetOverview();
  const d = status.data;
  return (
    <section className={card}>
      <div className="flex flex-wrap justify-between gap-2">
        <strong>设备与维修</strong>
        <div className="flex flex-wrap gap-5">
          <Link className={d?.unread_urgent ? "font-semibold text-red-600" : link} href="/monitor">
            数据质量与预警{d ? " · " + d.unread + " 条未读" : ""} →
          </Link>
          <Link className={link} href="/devices">
            接入与管理设备 →
          </Link>
          <Link className={link} href="/maintenance">
            维修工单 →
          </Link>
        </div>
      </div>
      {d ? (
        <div className="grid grid-cols-2 gap-3 md:grid-cols-6">
          {[
            ["仿真设备", d.simulation],
            ["真机设备", d.live],
            ["近一分钟入库", d.recent],
            ["在线节点", d.nodes],
            ["待办工单", d.pending],
            ["紧急 / 待复检", d.urgent + " / " + d.review],
          ].map(([k, v]) => (
            <div key={k}>
              <p className="text-ink-muted text-xs">{k}</p>
              <strong className="text-2xl tabular-nums">{v}</strong>
            </div>
          ))}
        </div>
      ) : (
        <p>
          {status.error
            ? "设备服务暂不可用，请检查后端版本与数据库迁移。"
            : "正在读取设备状态…"}
        </p>
      )}
    </section>
  );
}
