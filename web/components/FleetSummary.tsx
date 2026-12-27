"use client";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { ConsoleIcon } from "./ConsoleIcon";
import { get } from "@/lib/fleet";
export function useFleetOverview() {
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
    <Link
      href="/monitor"
      aria-live="polite"
      className={
        "rounded-md border px-2 py-1 text-xs tabular-nums " +
        (data.live_urgent ? "border-red-500 text-red-600" : "border-rule text-ink")
      }
      title={
        "未读预警 " + data.unread + " 条，真机持续高风险 " + data.live_urgent + " 条"
      }
    >
      <span className="hidden md:inline">
        {data.live_urgent ? "真机需复核 " : "未读预警 "}
      </span>
      <span className="md:hidden">预警 </span>
      {data.live_urgent || data.unread}
    </Link>
  );
}

export function FleetSummary() {
  const status = useFleetOverview();
  const d = status.data;
  return (
    <section className="dd-card dd-fleet">
      <div className="dd-row">
        <h2>设备与维修</h2>
        <Link href="/devices">
          设备管理 <ConsoleIcon name="next" size={15} />
        </Link>
      </div>
      {d ? (
        <>
          <div className="dd-device-counts">
            {[
              ["仿真设备", d.simulation],
              ["真机设备", d.live],
              ["在线节点", d.nodes],
              ["近一分钟入库", d.recent],
            ].map(([label, value]) => (
              <div key={label}>
                <span>{label}</span>
                <strong>{value}</strong>
              </div>
            ))}
          </div>
          <Link href="/monitor" className="dd-task">
            <ConsoleIcon name="monitor" />
            数据质量与预警
            <span className={d.unread_urgent ? "text-critical" : ""}>
              {d.unread} 条未读
            </span>
            <ConsoleIcon name="next" size={15} />
          </Link>
          <Link href="/maintenance" className="dd-task">
            <ConsoleIcon name="repair" />
            维修工单
            <span>
              {d.pending} 待办 · {d.urgent} 紧急 · {d.review} 待复检
            </span>
            <ConsoleIcon name="next" size={15} />
          </Link>
        </>
      ) : (
        <p className="text-ink-muted py-4 text-sm">
          {status.error
            ? "设备服务暂不可用，请检查后端版本与数据库迁移。"
            : "正在读取设备状态…"}
        </p>
      )}
    </section>
  );
}
