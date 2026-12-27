"use client";

import { ConsoleIcon } from "@/components/ConsoleIcon";
import Link from "next/link";
import { PageHeading } from "@/components/Workspace";
import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api/client";
import { AlertRepair } from "@/components/AlertRepair";

import { Panel, DataTable, Th, Td, Pagination, SkeletonRows, EmptyState, ErrorState, Button, Badge, RowChevron } from "@/components/ui/primitives";
import { AlertStateMachine } from "@/components/AlertStateMachine";
import { AlertStateBadge, SeverityBadge } from "@/components/badges";
import { CopyId, TechValue } from "@/components/tech";
import { useAlerts, useOutbox, useSummary } from "@/lib/api/queries";
import { humanize, technicalLine } from "@/lib/errors";
import { emptyAlertsHint } from "@/lib/hints";
import { useTenant } from "@/lib/providers";
import { ALERT_STATE_ORDER, formatTime, isActiveAlert, ALERT_STATE_LABEL } from "@/lib/domain";
import { componentName, eventTypeName } from "@/lib/vocabulary";
import type { AlertEvent, AlertState, PageParams } from "@/lib/api/types";

export default function AlertsPage() {
  const [page, setPage] = useState<PageParams>({ limit: 50, offset: 0 });
  const [stateFilter, setStateFilter] = useState<AlertState | null>(null);
  const alerts = useAlerts({ ...page, state: stateFilter ?? undefined });
  const summary = useSummary();
  const { tenant } = useTenant();
  const [openId, setOpenId] = useState<string | null>(null);

  function filterBy(state: AlertState | null) {
    setPage({ ...page, offset: 0 });
    setOpenId(null);
    setStateFilter(state);
  }
  const rows = alerts.data?.items ?? [];
  const counts = summary.data?.alerts_by_state;
  const total = counts ? Object.values(counts).reduce((n, v) => n + (v ?? 0), 0) : null;

  const open = rows.find((a) => a.event_id === openId) ?? null;

  return (
    <div className="stagger space-y-4">
      <PageHeading icon="alert" title="告警" hint="查看调查摘要，确认故障或标记误报">
        <Link href="/maintenance"><ConsoleIcon name="repair" />维修工单</Link>
      </PageHeading>

      <section className="dd-card dd-alert-filters" aria-label="按状态筛选告警">
        <div className="dd-filter-grid">
          <FilterChip state={null} count={total} total={total} active={stateFilter === null} onClick={() => filterBy(null)} />
          {ALERT_STATE_ORDER.map((s) => (
            <FilterChip key={s} state={s} count={counts ? (counts[s] ?? 0) : null}
              total={total} active={stateFilter === s} onClick={() => filterBy(s)} />
          ))}
        </div>
        <details>
          <summary>查看告警状态流转图</summary>
        {summary.isPending ? (
          <SkeletonRows rows={4} />
        ) : summary.isError ? (
          <ErrorState {...humanize(summary.error)} technical={technicalLine(summary.error)} onRetry={() => summary.refetch()} />
        ) : (
          <AlertStateMachine
            counts={summary.data.alerts_by_state}
            selected={stateFilter}
            onSelect={filterBy}
          />
        )}
        </details>
      </section>

      <Panel
        title={stateFilter ? ALERT_STATE_LABEL[stateFilter] + "告警" : "告警事件"}
        subtitle={alerts.data ? `共 ${alerts.data.total} 条` : "加载中"}
        actions={
          <Button size="sm" onClick={() => alerts.refetch()} disabled={alerts.isFetching}>
            <ConsoleIcon name="refresh" size={14} />
            {alerts.isFetching ? "刷新中…" : "刷新"}
          </Button>
        }
      >

        {alerts.isPending ? (
          <SkeletonRows rows={6} />
        ) : alerts.isError ? (
          <ErrorState {...humanize(alerts.error)} technical={technicalLine(alerts.error)} onRetry={() => alerts.refetch()} />
        ) : rows.length === 0 ? (
          <EmptyState
            title={stateFilter ? `没有「${ALERT_STATE_LABEL[stateFilter]}」状态的告警` : "暂无告警"}
            hint={emptyAlertsHint(tenant, stateFilter ? ALERT_STATE_LABEL[stateFilter] : null)}
          />
        ) : (
          <>
            <DataTable className="dd-alert-table"
              head={
                <>
                  <Th sticky>事件 ID</Th>
                  <Th>类型</Th>
                  <Th>状态</Th>
                  <Th>严重度</Th>
                  <Th numeric>置信度</Th>
                  <Th>时间</Th>
                  <Th>操作</Th>
                </>
              }
            >
              {rows.map((a) => (
                <tr key={a.event_id} className="group border-b border-rule hover:bg-paper-sunken/60">
                  <Td sticky>
                    <CopyId id={a.event_id} short={16} />
                  </Td>
                  <Td>
                    {a.event_type ? eventTypeName(a.event_type) : "—"}
                    <TechValue value={a.event_type} className="ml-1.5" label="事件类型标识" />
                  </Td>
                  <Td>
                    <AlertStateBadge state={a.state} />
                  </Td>
                  <Td>
                    <SeverityBadge severity={a.severity} />
                  </Td>
                  <Td numeric>
                    <span className="dd-confidence">
                      <span aria-hidden="true"><i style={{ width: `${Math.min(1, Math.max(0, a.confidence)) * 100}%` }} /></span>
                      {a.confidence.toFixed(2)}
                    </span>
                  </Td>
                  <Td>
                    <span className="text-xs text-ink-muted">
                      {a.detected_at ? "检测 " : a.created_at != null ? "创建 " : ""}
                      {formatTime(a.detected_at || a.created_at)}
                    </span>
                  </Td>
                  <Td>
                    <Button
                      size="sm"
                      variant="secondary"
                      onClick={() => setOpenId(a.event_id)}
                      aria-label={`查看告警 ${a.event_id} 的详情`}
                    >
                      详情
                      <RowChevron className="affordance-chevron" />
                    </Button>
                  </Td>
                </tr>
              ))}
            </DataTable>
            <Pagination
              count={alerts.data.count}
              total={alerts.data.total}
              limit={alerts.data.limit}
              offset={alerts.data.offset}
              hasMore={alerts.data.has_more}
              onChange={(offset) => setPage({ ...page, offset })}
            />
          </>
        )}
      </Panel>

      {open && <AlertDrawer key={open.event_id} alert={open} onClose={() => setOpenId(null)} />}
    </div>
  );
}

function FilterChip({
  state,
  count,
  total,
  active,
  onClick,
}: {
  state: AlertState | null;
  count: number | null;
  total: number | null;
  active: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={active}
      className="dd-filter"
      data-state={state ?? "all"}
    >
      <span>{state ? ALERT_STATE_LABEL[state] : "全部"}</span>
      <b>{count ?? "—"}</b>
      <span className="dd-share" aria-hidden="true">
        <i style={{ width: total && count ? `${(count / total) * 100}%` : "0%" }} />
      </span>
    </button>
  );
}

/** Detail drawer: summary, actions, the real transition history as a timeline,
 *  the linked investigation, and the outbox delivery status. */
function AlertDrawer({ alert, onClose }: { alert: AlertEvent; onClose: () => void }) {
  const cache = useQueryClient();
  const [choice, choose] = useState<"confirmed" | "false_positive" | "repaired" | null>(null);
  const [note,setNote] = useState("");
  const feedback = useQuery({queryKey:["feedback",alert.event_id],
    queryFn:({signal})=>api.feedbackHistory(alert.event_id, signal), retry:false});
  const report = useQuery({queryKey:["alert-report",alert.investigation_id],
    queryFn:({signal})=>api.getInvestigation(alert.investigation_id,{signal}),
    enabled:!!alert.investigation_id,retry:false});
  const review = useMutation({
    mutationFn: async (kind: "confirmed" | "false_positive" | "repaired") => {
      const result = await api.review(alert.event_id, kind, note.trim(), alert.event_revision);
      if (!result.state_applied) throw new Error("状态已变化，请刷新");
    },
    onSuccess: () => {
      void cache.invalidateQueries({ queryKey: ["alerts"] });
      void cache.invalidateQueries({ queryKey: ["summary"] });
      void cache.invalidateQueries({ queryKey: ["feedback"] });
      onClose();
    },
  });
  const outbox = useOutbox({ status: undefined }, { limit: 500 });

  const related = useMemo(
    () => (outbox.data?.items ?? []).filter((o) => (o.payload?.event_id || o.event_id) === alert.event_id),
    [outbox.data, alert.event_id],
  );

  return (
    <div className="fixed inset-0 z-40 flex justify-end" role="dialog" aria-modal="true" aria-label="告警详情">
      <button
        type="button"
        aria-label="关闭"
        onClick={onClose}
        className="drawer-scrim absolute inset-0 bg-ink/30 backdrop-blur-[2px]"
      />
      <div className="drawer-panel dd-alert-drawer glass relative ml-auto h-full w-full max-w-xl overflow-y-auto border-l border-rule-strong">
        <header className="glass sticky top-0 flex items-center justify-between gap-3 border-b border-rule px-5 py-3">
          <span
            aria-hidden
            className="pointer-events-none absolute inset-x-0 bottom-[-1px] h-px bg-gradient-to-r from-transparent via-spec-violet/50 to-transparent"
          />
          <div>
            <div className="flex items-center gap-2">
              <AlertStateBadge state={alert.state} />
              <SeverityBadge severity={alert.severity} />
              {isActiveAlert(alert.state) && (
                <Badge tone="warning" dot filled>
                  进行中
                </Badge>
              )}
            </div>
            <CopyId id={alert.event_id} className="mt-1" />
          </div>
          <Button size="sm" onClick={onClose}>
            关闭
          </Button>
        </header>

        <div className="space-y-5 px-5 py-4">
          <Section title="摘要">
            <p className="text-sm text-ink">{alert.summary || "（无摘要）"}</p>
            <dl className="mt-2 grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
              <Kv label="设备" value={alert.device_ref} />
              <Kv
                label="部件"
                value={componentName(alert.component_ref)}
                tech={alert.component_ref}
              />
              <Kv
                label="事件类型"
                value={alert.event_type ? eventTypeName(alert.event_type) : "—"}
                tech={alert.event_type ?? undefined}
              />
              <Kv label="修订号" value={String(alert.event_revision)} />
              <Kv label="策略版本" value={alert.policy_version || "—"} />
              <Kv label="证据回执" value={alert.evidence_receipt || "—"} />
            </dl>
          </Section>

          {report.data && <Section title="调查依据">
            {report.data.report.hypotheses.map((h,i)=><div key={i} className="mb-2 text-sm break-all">
              <p>{h.cause} · {h.status==="supported"?"有证据支持":h.status==="unsupported"?"不支持":"待核实"}</p>
              <p className="text-xs text-ink-muted">支持证据 {h.evidence_refs.join("、")||"无"} · 反证 {h.counter_evidence_refs.join("、")||"无"}</p>
            </div>)}
            {report.data.report.missing_evidence.length>0 && <p className="text-warning text-sm">缺少 {report.data.report.missing_evidence.join("、")}</p>}
            {!report.data.report.hypotheses.length && <p className="text-sm">报告未列出故障假设</p>}
          </Section>}
          {report.isError && <p className="text-warning text-sm">报告暂不可用，请核对调查记录。</p>}
          {["detected","confirmed","escalated"].includes(alert.state) && (
            <section className="space-y-3 rounded-lg border border-warning p-4">
              <h3 className="text-sm font-semibold">{alert.state==="detected"?"人工复核":"维修反馈"}</h3>
              {choice ? (
                <>
                  <p className="text-sm">将此告警标记为{choice === "confirmed" ? "已确认故障" : choice==="repaired"?"已修复并关闭":"误报"}并记录反馈？</p>
                  <textarea aria-label="反馈说明" value={note} className="w-full rounded border border-rule bg-panel p-2 text-sm"
                    maxLength={2000} placeholder="复核依据、维修措施或复检结果" onChange={e=>setNote(e.target.value)} />
                  <Button variant="primary" disabled={review.isPending} onClick={() => review.mutate(choice)}>提交反馈</Button>
                  <Button variant="ghost" disabled={review.isPending} onClick={() => choose(null)}>取消</Button>
                </>
              ) : (
                <div className="flex gap-2">
                  {alert.state==="detected"?<>
                    <Button onClick={() => choose("confirmed")}>确认故障</Button>
                    <Button onClick={() => choose("false_positive")}>标记误报</Button>
                  </>:<AlertRepair alert={alert} close={()=>choose("repaired")}/>}
                </div>
              )}
              {review.isError && <p role="alert" className="text-warning">提交失败，请刷新并核对告警状态。</p>}
            </section>
          )}
          {feedback.isError&&<p className="text-warning text-sm">暂无可用的反馈记录。</p>}
          {!!feedback.data?.items.length&&<Section title="复核与维修记录">
            {feedback.data.items.map((f,i)=><p key={i} className="text-sm break-words">
              {new Date(f.created_at*1000).toLocaleString("zh-CN")} · {f.kind==="repaired"?"已修复":f.kind==="confirmed"?"确认故障":f.kind==="false_positive"?"误报":"无需处理"} {f.note}
            </p>)}
          </Section>}
          {alert.recommended_actions.length > 0 && (
            <Section title="建议动作">
              <ul className="space-y-1.5 text-sm text-ink">
                {alert.recommended_actions.map((a, i) => (
                  <li key={i} className="flex gap-2">
                    <span aria-hidden className="text-primary">
                      ▸
                    </span>
                    {a}
                  </li>
                ))}
              </ul>
            </Section>
          )}

          <Section title="状态流转历史" subtitle="每条流转均由后端审计留痕">
            <HistoryTimeline alert={alert} />
          </Section>

          {alert.investigation_id && (
            <Section title="关联调查">
              <p className="text-sm text-ink-muted">
                本次告警来自调查{" "}
                <code className="reading text-ink">{alert.investigation_id}</code>。可在调查台查看其报告。
              </p>
            </Section>
          )}

          <Section title="投递状态" subtitle={outbox.data?.has_more ? "当前仅匹配最早 500 条投递记录" : "与该告警关联的投递记录"}>
            {outbox.isPending ? (
              <SkeletonRows rows={2} />
            ) : outbox.isError ? (
              <button type="button" className="text-sm text-primary" onClick={()=>outbox.refetch()}>
                投递记录读取失败，点击重试
              </button>
            ) : related.length === 0 ? (
              <p className="text-sm text-ink-muted">已加载的记录中没有匹配项。</p>
            ) : (
              <ul className="space-y-1.5">
                {related.map((o, i) => (
                  <li key={i} className="flex items-center justify-between text-sm">
                    <span>修订 {o.revision ?? o.payload?.event_revision ?? o.id ?? "—"}</span>
                    <span className="text-xs text-ink-muted">尝试 {o.attempts ?? "—"} 次</span>
                    <span className={o.status === "delivered" ? "text-confirmed" : "text-ink"}>
                      {o.status === "delivered" ? "已投递" : o.status === "pending" ? "待投递" : o.status === "failed" ? "投递失败" : o.status ?? "—"}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </Section>
        </div>
      </div>
    </div>
  );
}

function Section({
  title,
  subtitle,
  children,
}: {
  title: string;
  subtitle?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <section>
      <h3 className="text-xs font-semibold uppercase tracking-wide text-ink-muted">{title}</h3>
      {subtitle && <p className="mt-0.5 text-[11px] text-ink-faint">{subtitle}</p>}
      <div className="mt-2">{children}</div>
    </section>
  );
}

function Kv({ label, value, tech }: { label: string; value: string; tech?: string }) {
  return (
    <div>
      <dt className="text-xs text-ink-faint">{label}</dt>
      <dd className="break-all text-ink">{value}</dd>
      {tech && <TechValue value={tech} label={label} className="break-all" />}
    </div>
  );
}

function HistoryTimeline({ alert }: { alert: AlertEvent }) {
  const entries = alert.history ?? [];
  if (entries.length === 0) {
    return <p className="text-sm text-ink-muted">没有流转记录（该事件尚未经历状态变化）。</p>;
  }
  return (
    <ol className="relative space-y-3 border-l border-rule pl-4">
      {entries.map((h, i) => (
        <li key={i} className="relative">
          <span
            aria-hidden
            className="absolute -left-[21px] top-1 h-2.5 w-2.5 rounded-full border border-rule-strong bg-panel"
          />
          <div className="flex items-center gap-2 text-sm">
            <span className="text-ink-faint">{h.from ? ALERT_STATE_LABEL[h.from] : "—"}</span>
            <span aria-hidden className="text-ink-faint">
              →
            </span>
            <span className="font-medium text-ink">{ALERT_STATE_LABEL[h.to]}</span>
          </div>
          <div className="reading mt-0.5 text-[11px] text-ink-faint">
            {formatTime(h.at)}
            {h.reason ? ` · ${h.reason}` : ""}
          </div>
        </li>
      ))}
    </ol>
  );
}
