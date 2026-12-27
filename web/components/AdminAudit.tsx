"use client";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ConsoleIcon } from "./ConsoleIcon";
import { PageHeading, StatGrid, ViewTabs } from "./Workspace";
import { Badge, Button, DataTable, EmptyState, ErrorState, Pagination, SkeletonRows, Td, Th } from "./ui/primitives";
import { request } from "@/lib/api/client";
import { field } from "@/lib/fleet";
import { failureHint, results, siteTime, type AuditPage, type Outcome } from "@/lib/admin-reports";

const tabs = [["", "全部结果"], ["allowed", "成功"], ["denied", "拒绝"], ["error", "失败"], ["other", "其他"]] as const;
const tones = { allowed: "confirmed", denied: "warning", error: "critical", other: "suppressed" } as const;
const initial = { actor: "", action: "", start: "", end: "" };
const actions = new Map([
  ["auth.denied", "访问校验未通过"], ["admin.login", "登录管理端"], ["admin.logout", "退出管理端"],
  ["ops.access", "访问运维功能"], ["alert.ack", "确认告警"], ["oncall.put", "更新值班安排"],
  ["rawlog.read", "查看原始日志"], ["fleet.minutes.purge", "清理监测汇总"],
  ["tenant.export", "导出站点数据"], ["tenant.purge", "清理站点数据"],
]);

export function AdminAudit() {
  const [draft, edit] = useState(initial);
  const [filters, apply] = useState(initial);
  const [outcome, select] = useState<Outcome | "">("");
  const [offset, page] = useState(0);
  const query = { ...filters, outcome, offset, limit: 25 };
  const audit = useQuery({
    queryKey: ["admin", "audit", query],
    queryFn: ({ signal }) => request<AuditPage>("/v1/admin/audit", { query, signal }),
    gcTime: 0,
    retry: false,
  });
  const data = audit.isError ? undefined : audit.data;
  const invalid = !!draft.start && !!draft.end && draft.start > draft.end;
  function reset() {
    edit(initial);
    apply(initial);
    select("");
    page(0);
  }

  return (
    <div className="dd-home">
      <PageHeading title="操作日志" hint="仅显示本站点已记录的操作，时间统一为北京时间（UTC+8）。">
        <button type="button" onClick={() => void audit.refetch()} disabled={audit.isFetching}>
          <ConsoleIcon name="refresh" size={16} />{audit.isFetching ? "刷新中" : "刷新"}
        </button>
      </PageHeading>
      <ViewTabs label="按操作结果筛选" items={tabs} active={outcome}
        onChange={value => { select(value); page(0); }} />
      <div className="dd-overview">
        {data && <StatGrid cards={[
          ["stack", "匹配记录", data.total, "当前筛选范围"],
          ["check", "操作成功", data.counts.allowed ?? 0, "已允许或执行成功"],
          ["alert", "操作拒绝", data.counts.denied ?? 0, "未通过访问检查"],
          ["monitor", "执行失败", data.counts.error ?? 0, "已记录的执行错误"],
        ]} />}
        <section className="dd-card dd-section space-y-4">
          <h2>筛选记录</h2>
          <form className="flex flex-wrap items-end gap-3" onSubmit={event => {
            event.preventDefault();
            if (invalid) return;
            apply({ ...draft, actor: draft.actor.trim(), action: draft.action.trim() });
            page(0);
          }}>
            <label className="min-w-0 flex-[1_1_150px]">操作人
              <input className={field} value={draft.actor} placeholder="完整账号或主体标识"
                maxLength={160} onChange={e => edit({ ...draft, actor: e.target.value })} />
            </label>
            <label className="min-w-0 flex-[1_1_150px]">动作
              <input className={field} value={draft.action} placeholder="例如 alert.ack"
                maxLength={80} onChange={e => edit({ ...draft, action: e.target.value })} />
            </label>
            <label className="min-w-0 flex-[1_1_150px]">开始日期
              <input type="date" className={field} value={draft.start}
                onChange={e => edit({ ...draft, start: e.target.value })} />
            </label>
            <label className="min-w-0 flex-[1_1_150px]">结束日期
              <input type="date" className={field} value={draft.end}
                onChange={e => edit({ ...draft, end: e.target.value })} />
            </label>
            <div className="flex gap-2">
              <Button type="submit" variant="primary" disabled={invalid}>查询</Button>
              <Button type="button" onClick={reset}>重置</Button>
            </div>
          </form>
          {invalid ? <p role="alert" className="text-sm text-critical">开始日期不能晚于结束日期。</p>
            : <p className="text-xs text-ink-muted">操作人和动作按完整值匹配。日期包含首尾两天，留空表示不限。</p>}
        </section>
        <section className="dd-card dd-section min-w-0 space-y-4" aria-busy={audit.isFetching}>
          <div className="dd-row">
            <h2>操作记录</h2>
            <span className="text-xs text-ink-muted">按时间从新到旧</span>
          </div>
          {audit.isError ? (
            <ErrorState title="操作日志读取失败" hint={failureHint(audit.error)} onRetry={() => void audit.refetch()} />
          ) : !data ? <SkeletonRows rows={5} /> : !data.items.length ? (
            <EmptyState title="没有匹配的操作记录" hint="可放宽筛选条件，或确认本站点是否已产生审计记录。"
              action={<Button type="button" onClick={reset}>查看全部记录</Button>} />
          ) : (
            <>
              <DataTable head={<><Th sticky>操作人</Th><Th>动作</Th><Th>结果</Th><Th>时间（北京时间）</Th></>}>
                {data.items.map((item, i) => (
                  <tr key={data.offset + i} className="group border-b border-rule hover:bg-paper-sunken/60">
                    <Td sticky>{item.actor === "anonymous" ? "匿名" : item.actor}</Td>
                    <Td>
                      {actions.has(item.action) && <span className="mr-2">{actions.get(item.action)}</span>}
                      <span className="text-ink-muted">{item.action}</span>
                    </Td>
                    <Td><Badge tone={tones[item.outcome]} dot>{results[item.outcome]}</Badge></Td>
                    <Td className="whitespace-nowrap tabular-nums">{siteTime(item.ts * 1000)}</Td>
                  </tr>
                ))}
              </DataTable>
              <Pagination count={data.items.length} total={data.total} offset={data.offset}
                limit={data.limit} hasMore={data.has_more} onChange={page} />
            </>
          )}
        </section>
      </div>
    </div>
  );
}
