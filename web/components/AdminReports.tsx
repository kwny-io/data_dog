"use client";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ConsoleIcon } from "./ConsoleIcon";
import { PageHeading, StatGrid, ViewTabs } from "./Workspace";
import { Button, DataTable, EmptyState, ErrorState, SkeletonRows, Td, Th } from "./ui/primitives";
import { request } from "@/lib/api/client";
import { field } from "@/lib/fleet";
import {
  columns, downloadReport, failureHint, periods, siteTime, type Period, type Report,
} from "@/lib/admin-reports";

const hints = {
  day: "选择要查看的自然日。",
  week: "按所选日期所在周统计，周一至周日。",
  month: "按所选日期所在自然月统计。",
  range: "日期包含首尾两天，最长 366 天。",
};

export function AdminReports() {
  const [period, select] = useState<Period>("day");
  const [anchor, setAnchor] = useState(() => siteTime(Date.now()).slice(0, 10));
  const [start, setStart] = useState(anchor);
  const [end, setEnd] = useState(anchor);
  const [exportFailed, setExportFailed] = useState(false);
  const range = period === "range";
  const span = (Date.parse(end) - Date.parse(start)) / 86400000;
  const valid = range ? span >= 0 && span < 366 : !!anchor;
  const query = range ? { period, start, end } : { period, anchor };
  const report = useQuery({
    queryKey: ["admin", "reports", query],
    queryFn: ({ signal }) => request<Report>("/v1/admin/reports", { query, signal }),
    enabled: valid,
    gcTime: 0,
    retry: false,
  });
  const data = valid && !report.isError ? report.data : undefined;
  function download() {
    if (!data) return;
    try {
      downloadReport(data);
      setExportFailed(false);
    } catch {
      setExportFailed(true);
    }
  }
  return (
    <div className="dd-home">
      <PageHeading title="报表中心" hint="统计本站点的设备、监测预警、业务告警和维修工单。日期按北京时间（UTC+8）划分。">
        <button type="button" disabled={!valid || report.isFetching} onClick={() => void report.refetch()}>
          <ConsoleIcon name="refresh" size={16} />{report.isFetching ? "刷新中" : "刷新"}
        </button>
        <button type="button" className="dd-primary" disabled={!data || report.isFetching} onClick={download}>
          <ConsoleIcon name="archive" size={16} />导出 CSV
        </button>
      </PageHeading>
      <ViewTabs label="报表周期" items={periods} active={period}
        onChange={value => { select(value); setExportFailed(false); }} />
      <div className="dd-overview">
        <section className="dd-card dd-section space-y-3" aria-label="报表日期">
          <div className="flex flex-wrap items-end gap-3">
            {range ? <>
              <label>开始日期
                <input className={field} type="date" value={start}
                  onChange={e => { setStart(e.target.value); setExportFailed(false); }} />
              </label>
              <label>结束日期
                <input className={field} type="date" value={end}
                  onChange={e => { setEnd(e.target.value); setExportFailed(false); }} />
              </label>
            </> : <>
              <label>统计日期
                <input className={field} type="date" value={anchor}
                  onChange={e => { setAnchor(e.target.value); setExportFailed(false); }} />
              </label>
              <Button type="button" onClick={() => setAnchor(siteTime(Date.now()).slice(0, 10))}>今天</Button>
            </>}
            <p className="pb-2 text-sm text-ink-muted">{hints[period]}</p>
          </div>
          {!valid && <p role="alert" className="text-sm text-critical">
            {range ? "请选择有效的起止日期，开始日期不能晚于结束日期，含首尾最多 366 天。" : "请选择统计日期。"}
          </p>}
          {exportFailed && <p role="alert" className="text-sm text-critical">无法生成 CSV，请检查浏览器下载设置后重试。</p>}
        </section>
        {valid && (report.isError ? (
          <ErrorState title="报表读取失败" hint={failureHint(report.error)} onRetry={() => void report.refetch()} />
        ) : data ? <ReportSummary report={data} /> : <SkeletonRows rows={6} />)}
      </div>
    </div>
  );
}

function ReportSummary({ report }: { report: Report }) {
  const { inventory, totals } = report;
  const empty = !totals.warnings && !totals.alerts && !totals.orders_updated;
  return (
    <>
      <StatGrid cards={[
        ["device", "当前登记设备", inventory.total, "真机 " + inventory.live + " · 仿真 " + inventory.simulation],
        ["monitor", "监测预警", totals.warnings, "其中紧急 " + totals.urgent + " 条"],
        ["alert", "新增告警", totals.alerts, "其中严重 " + totals.critical + " 条"],
        ["repair", "更新工单", totals.orders_updated, "其中已关闭 " + totals.orders_closed + " 单"],
      ]} />
      <section className="dd-card dd-section min-w-0 space-y-4">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h2>每日明细</h2>
          <span className="text-sm tabular-nums">{report.start} 至 {report.end}</span>
        </div>
        {empty ? (
          <EmptyState title="区间内暂无业务记录" hint="可调整日期查看其他时段。设备数仍按当前档案统计。" />
        ) : (
          <DataTable head={<><Th sticky>日期</Th>{columns.map(([key, label]) =>
            <Th key={key} numeric>{label}</Th>)}</>}>
            {report.days.map(day => (
              <tr key={day.date} className="group border-b border-rule hover:bg-paper-sunken/60">
                <Td sticky className="whitespace-nowrap tabular-nums">{day.date}</Td>
                {columns.map(([key]) => <Td numeric key={key}>{day[key].toLocaleString("zh-CN")}</Td>)}
              </tr>
            ))}
          </DataTable>
        )}
        <div className="space-y-1 text-xs leading-relaxed text-ink-muted">
          <p>生成于 {siteTime(Date.parse(report.generated_at))}（北京时间）。当前启用设备 {inventory.enabled} 台，设备档案按生成时的状态统计。</p>
          <p>监测预警按首次触发时间，业务告警按入库时间，分别统计。工单按最后更新时间计入，后续更新会改变历史归属。</p>
          <p>业务记录包括本站点的仿真和真机数据。CSV 包含汇总及逐日明细，汇总行无需重复相加。</p>
        </div>
      </section>
    </>
  );
}
