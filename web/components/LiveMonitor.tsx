"use client";

import Link from "next/link";
import { card, link, stamp, type FleetWarning, type Monitor } from "@/lib/fleet";
import { componentName } from "@/lib/vocabulary";

const levels = {
  normal: "未预警",
  unknown: "暂无判定",
  urgent: "优先复核",
  watch: "需关注",
};
const states = { active: "持续中", recovered: "已恢复", historical: "历史补录" };
const signals: Record<string, [string, string]> = {
  temperature: ["温度", "°C"],
  current: ["电流", "A"],
  torque: ["扭矩", "N·m"],
};

function time(seconds: number | null) {
  return seconds ? stamp(seconds) : "暂无记录";
}

function age(seconds: number | null) {
  if (seconds == null) return "未知";
  if (seconds < 0) return "设备时钟超前";
  if (seconds < 60) return Math.floor(seconds) + " 秒";
  if (seconds < 3600) return Math.floor(seconds / 60) + " 分钟";
  if (seconds < 86400) return Math.floor(seconds / 3600) + " 小时";
  return Math.floor(seconds / 86400) + " 天";
}

export function LiveMonitor({
  monitor,
  frozen,
  onReplay,
}: {
  monitor: Monitor;
  frozen: boolean;
  onReplay: (warning: FleetWarning) => void;
}) {
  const q = monitor.quality;
  const status = q.replayed ? "回放或补传" : frozen ? "快照" : q.fresh ? "采样正常更新" : "未收到新鲜采样";
  return (
    <section className={card}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="font-semibold">整机健康与数据质量 · {status}</h2>
        <Link className={link} href={{ pathname: "/monitor" }}>全部设备质量 →</Link>
      </div>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        {[
          ["整机健康分", monitor.score == null ? "—" : monitor.score + " / 100", levels[monitor.level]],
          ["部件覆盖率", q.coverage.toFixed(1) + "%", q.components + " 个部件有读数"],
          ["采样频率", q.hz == null ? "—" : q.hz.toFixed(2) + " Hz", "采样时延 " + age(q.age_s)],
          ["持续预警", String(monitor.active), "最近记录 " + monitor.warnings.length + " 条"],
        ].map(([label, value, note]) => (
          <div className="bg-panel/60 rounded-lg border border-rule p-3" key={label}>
            <p className="text-xs text-ink-muted">{label}</p>
            <p className="my-1 text-xl font-semibold tabular-nums">{value}</p>
            <p className="text-xs">{note}</p>
          </div>
        ))}
      </div>
      <p className="text-xs text-ink-muted">
        末次采样 {time(q.last_event)} · 最近接收 {time(q.last_receive)} · 评估更新 {time(monitor.updated)}
      </p>
      {!q.fresh && !q.replayed && <p className="font-medium text-amber-600">采样不足或过期，请核对采集状态后再判断设备健康。</p>}
      {monitor.score == null && <p>整机评分暂不可用。需采齐 12 个关节和已设阈值的指标。</p>}
      {!!q.missing.length && (
        <p className="break-all">缺少部件 · {q.missing.map((part) => componentName(part)).join("、")}</p>
      )}
      {!!q.issues.length && <p className="break-all text-amber-600">{q.issues.join(" · ")}</p>}
      <div className="border-t border-rule pt-3">
        <h3 className="font-semibold">持续预警记录</h3>
        <p className="mt-1 text-xs text-ink-muted">
          由后台逐批记录，与下方回放的筛选和试算阈值相互独立。点击回放查看预警开始前后各 30 秒的采样。
        </p>
      </div>
      {!monitor.warnings.length && <p>暂无预警记录</p>}
      <ol className="max-h-80 space-y-3 overflow-auto">
        {monitor.warnings.map((w) => {
          const [signal, unit] = signals[w.signal] ?? [w.signal, ""];
          return (
            <li key={w.id} className="border-l-2 border-rule pl-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span>
                  <strong className={w.state === "active" ? (w.level === "urgent" ? "text-red-500" : "text-amber-600") : "text-ink-muted"}>
                    {states[w.state]} · {levels[w.level]}
                  </strong>
                  {" · "}{componentName(w.component)} · {signal}
                  {w.combined && " · 多指标"}{w.replayed && " · 回放或补传"}
                  {w.grouped && " · 重复提醒已合并"}
                  {!!w.acknowledged && " · 已知悉"}
                  {w.order_id && <Link className={link} href={{
                    pathname: "/maintenance", query: { order_id: w.order_id },
                  }}> · 查看工单 →</Link>}
                </span>
                <button className={link} type="button" onClick={() => onReplay(w)}>回放起点 →</button>
              </div>
              <p className="my-1 break-all">{w.reason} · 峰值 {w.peak.toFixed(2)} {unit} · 阈值 {w.limit} {unit} · {w.count} 次</p>
              <p className="text-xs text-ink-muted">
                首次 {time(w.start)} · 末次 {time(w.last)}
                {w.recovered != null && " · 恢复 " + time(w.recovered)}
              </p>
            </li>
          );
        })}
      </ol>
    </section>
  );
}
