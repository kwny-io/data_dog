"use client";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { get, card, link } from "@/lib/fleet";
export function FleetSummary() {
  const status = useQuery({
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
      }>("/overview"),
    refetchInterval: 15000,
    retry: false,
  });
  const d = status.data;
  return (
    <section className={card}>
      <div className="flex flex-wrap justify-between gap-2">
        <strong>设备与维修</strong>
        <div className="flex gap-5">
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
            ["近一分钟上报", d.recent],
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
