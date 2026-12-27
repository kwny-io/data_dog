"use client";

import { Fragment, useRef, useState } from "react";
import { useIsMutating, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { z } from "zod";
import { ApiError, request } from "@/lib/api/client";
import { formatTime, type Tone } from "@/lib/domain";
import { humanize } from "@/lib/errors";
import { field } from "@/lib/fleet";
import { useTenant } from "@/lib/providers";
import { ConsoleIcon } from "./ConsoleIcon";
import { PageHeading, QuietState, StatGrid, ViewTabs } from "./Workspace";
import { Badge, Button, DataTable, ErrorState, Panel, SkeletonRows, Td, Th } from "./ui/primitives";

// Whitelist fields before caching. Older servers may include raw destinations and errors.
const address = /[:/@?=&\\]/;
const plainName = z.string().transform(text => address.test(text) ? "已隐藏" : text);
const recipient = z.object({
  assignee: plainName.nullish(),
  level: z.number(),
  channel: z.string().nullish(),
});
const shift = recipient.extend({
  rota_id: z.string().optional(),
  domain: plainName,
  start_at: z.number(),
  end_at: z.number(),
});
const schedule = z.object({
  items: z.array(shift), resolved: shift.nullable(),
  delivery_enabled: z.boolean().optional(),
  default_im_configured: z.boolean().optional(),
  max_level: z.number().int().min(1).max(6).optional(),
});
const delivery = recipient.extend({
  delivery_id: z.string(),
  event_id: z.string().min(1),
  status: z.string(),
  attempts: z.number().nullish(),
  sent_at: z.number().nullish(),
  ack_deadline: z.number().nullish(),
  acked_at: z.number().nullish(),
  has_error: z.boolean().nullish(),
});
const deliveries = z.object({ items: z.array(delivery) });
const acknowledgement = z.object({ acked: z.number().int().nonnegative() });
type Shift = z.infer<typeof shift>;
type Delivery = z.infer<typeof delivery>;
type Tab = "deliveries" | "schedule";
const states: Record<string, [string, Tone]> = {
  pending: ["待确认", "warning"],
  failed: ["失败", "critical"],
  escalated: ["已升级", "primary"],
  acked: ["已确认", "confirmed"],
};

function channel(value: string | null | undefined) {
  if (value === "im") return "群机器人";
  if (value === "email") return "邮件";
  if (value === "webhook") return "Webhook";
  return "其他渠道";
}

function level(n: number) {
  return ["", "一线", "二线", "专家"][n] || `第 ${n} 级`;
}

function domain(value: string) {
  return value === "*" ? "全部领域" : value;
}

function Problem({ error, retry }: { error: unknown; retry?: () => void }) {
  // Don't echo proxy details, which can contain addresses on older deployments.
  const safeError = error instanceof ApiError && error.status === 403
    ? new ApiError({ status: 403, code: "denied" })
    : error;
  const { title, hint, retryable } = humanize(safeError);
  return <ErrorState title={title} hint={hint} onRetry={retryable ? retry : undefined} />;
}

function useDeliveries(tenant: string, status = "", event = "", enabled = true) {
  return useQuery({
    enabled,
    queryKey: ["notifications", tenant, status, event],
    queryFn: async ({ signal }) =>
      deliveries.parse(await request("/v1/notifications", {
        signal, query: { newest: "true", limit: 50, status, event_id: event },
      })).items,
    retry: false,
    refetchInterval: 30_000,
  });
}

export function NotificationCenter() {
  const { tenant } = useTenant();
  return <Center key={tenant} tenant={tenant} />;
}

function Center({ tenant }: { tenant: string }) {
  const [tab, setTab] = useState<Tab>("deliveries");
  const [status, setStatus] = useState("");
  const [search, setSearch] = useState("");
  const [event, setEvent] = useState("");
  const rota = useQuery({
    queryKey: ["oncall", tenant],
    // Omit "at": the server resolves the active shift against its own clock.
    queryFn: async ({ signal }) => schedule.parse(await request("/v1/oncall", { signal })),
    retry: false,
    refetchInterval: 30_000,
  });
  const latest = useDeliveries(tenant);
  const filtered = !!(status || event);
  const matches = useDeliveries(tenant, status, event, filtered);
  const records = filtered ? matches : latest;
  const current = rota.data?.resolved;
  const busy = rota.isFetching || latest.isFetching || records.isFetching;

  function filter(value: string) {
    setStatus(value);
    setEvent("");
    setSearch("");
    setTab("deliveries");
  }
  function count(value: string) {
    if (latest.isError) return "—";
    return latest.data?.filter(row => row.status === value).length;
  }
  function refresh() {
    void rota.refetch();
    void latest.refetch();
    if (filtered) void records.refetch();
  }

  return (
    <div>
      <PageHeading icon="inbox" title="通知中心" hint="核对值班安排，查看投递结果并接手待处理的告警">
        <button type="button" disabled={busy} onClick={refresh}>
          <ConsoleIcon name="refresh" />{busy ? "刷新中…" : "刷新"}
        </button>
        <button type="button" className="dd-primary" onClick={() => setTab("schedule")}>
          <ConsoleIcon name="plus" />安排值班
        </button>
      </PageHeading>
      <ViewTabs<Tab> label="通知视图" active={tab} onChange={setTab}
        items={[["deliveries", "投递记录"], ["schedule", "值班安排"]]} />

      <div className="dd-overview">
        <section className="dd-card dd-section" aria-label="当前值班">
          {rota.isPending ? <SkeletonRows rows={1} /> : rota.isError ? (
            <Problem error={rota.error} retry={() => void rota.refetch()} />
          ) : (
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-3">
                <h2>当前值班</h2>
                {current ? <>
                  <Badge tone="primary" dot>{level(current.level)}</Badge>
                  <strong className="break-all text-base">{current.assignee || "未填写值班人"}</strong>
                  <span className="text-sm text-ink-muted">
                    {domain(current.domain)} · {channel(current.channel)}
                  </span>
                </> : <span className="text-sm text-ink-muted">当前时段无人值班</span>}
              </div>
              {current && <p className="flex items-center gap-2 text-sm text-ink-muted">
                <ConsoleIcon name="time" size={16} />{formatTime(current.start_at)} — {formatTime(current.end_at)}
              </p>}
            </div>
          )}
          {rota.data?.delivery_enabled === false ? (
            <p className="text-sm text-ink-muted">外部通知已关闭。仍可安排值班和确认已有记录，系统不会向外发送消息。</p>
          ) : rota.data?.default_im_configured === false ? (
            <p className="text-sm text-warning">尚未设置默认群机器人地址，使用默认渠道的排班无法外发。</p>
          ) : null}
        </section>

        {tab === "schedule" ? (
          rota.isSuccess && <Schedule tenant={tenant} shifts={rota.data.items} maxLevel={rota.data.max_level ?? 3} />
        ) : <>
          <StatGrid motifs={["dial", "flux", "layers", "verified"]} cards={[
            ["time", "待确认", count("pending"), "等待接手", () => filter("pending")],
            ["alert", "失败", count("failed"), "升级链已结束", () => filter("failed")],
            ["stack", "已升级", count("escalated"), "本级已结束", () => filter("escalated")],
            ["check", "已确认", count("acked"), "已停止升级", () => filter("acked")],
          ]} />
          {latest.isError && filtered && (
            <Problem error={latest.error} retry={() => void latest.refetch()} />
          )}
          <Panel title="最近投递" subtitle="上方统计取最近 50 条记录。筛选后按时间倒序显示至多 50 条。">
            <form className="dd-section flex flex-wrap items-center gap-3" onSubmit={e => {
              e.preventDefault();
              setEvent(search.trim());
            }}>
              <select className={field + " sm:max-w-36"} value={status} aria-label="投递状态"
                onChange={e => setStatus(e.target.value)}>
                <option value="">全部状态</option>
                {Object.entries(states).map(([value, [label]]) =>
                  <option key={value} value={value}>{label}</option>)}
              </select>
              <input type="search" className={field + " sm:max-w-72"} value={search}
                aria-label="告警事件 ID" placeholder="输入完整告警事件 ID" maxLength={80}
                onChange={e => setSearch(e.target.value)} />
              <Button type="submit">查询</Button>
              {(status || event || search) && (
                <Button type="button" variant="ghost" onClick={() => filter("")}>清空筛选</Button>
              )}
            </form>
            {records.isPending ? <SkeletonRows rows={4} /> : records.isError ? (
              <Problem error={records.error} retry={() => void records.refetch()} />
            ) : (
              <Ledger key={JSON.stringify([status, event])} tenant={tenant} rows={records.data}
                filtered={filtered} />
            )}
          </Panel>
        </>}
      </div>
    </div>
  );
}

function Ledger({ tenant, rows, filtered }: { tenant: string; rows: Delivery[]; filtered: boolean }) {
  const cache = useQueryClient();
  const [selected, select] = useState<Delivery | null>(null);
  const submitting = useRef(false);
  const mutationKey = ["notifications", tenant, "ack"];
  const accepting = useIsMutating({ mutationKey }) > 0;
  const ack = useMutation({
    mutationKey,
    retry: false,
    mutationFn: async (eventId: string) => acknowledgement.parse(await request(
      `/v1/alerts/${encodeURIComponent(eventId)}/ack`, { method: "POST" },
    )).acked,
    onSettled: async () => {
      select(null);
      await Promise.all([
        cache.invalidateQueries({ queryKey: ["notifications", tenant] }),
        cache.invalidateQueries({ queryKey: ["alerts"] }),
        cache.invalidateQueries({ queryKey: ["summary"] }),
        cache.invalidateQueries({ queryKey: ["fleet", "review"] }),
      ]);
      submitting.current = false;
    },
  });

  return (
    <>
      {ack.isError && <Problem error={ack.error} />}
      {ack.isSuccess && <p role="status" className="border-t border-rule px-5 py-3 text-sm">
        {ack.data > 0 ? `已确认接收 ${ack.data} 条通知，该告警已停止升级。` : "该告警已无待确认通知。"}
      </p>}
      {!rows.length ? (
        <QuietState icon="alert">{filtered ? "没有符合筛选条件的投递记录" : "暂无投递记录"}</QuietState>
      ) : (
        <DataTable head={<>
          <Th>告警事件</Th><Th>接收人 / 渠道</Th><Th>状态</Th><Th>投递尝试</Th><Th>确认时间</Th><Th>操作</Th>
        </>}>
          {rows.map(row => {
            const [label, tone] = Object.hasOwn(states, row.status)
              ? states[row.status]! : ["未知状态", "suppressed"] as const;
            // React Query preserves row identity only while the server snapshot is unchanged.
            const confirming = selected === row && row.status === "pending";
            return (
              <Fragment key={row.delivery_id}>
                <tr className="border-b border-rule hover:bg-paper-sunken/60">
                  <Td className="min-w-36 max-w-60">
                    <span className="reading break-all">{row.event_id}</span>
                  </Td>
                  <Td className="min-w-32">
                    <div className="break-all font-medium">{row.assignee || "未记录"}</div>
                    <small className="text-xs text-ink-muted">{level(row.level)} · {channel(row.channel)}</small>
                  </Td>
                  <Td className="whitespace-nowrap">
                    <Badge dot tone={tone}>
                      {row.status === "escalated" && row.has_error ? "本级已结束" : label}
                    </Badge>
                    {row.has_error && <span className="mt-1 block text-xs text-critical">有异常记录</span>}
                  </Td>
                  <Td className="whitespace-nowrap">
                    {row.attempts == null ? "—" : `${row.attempts} 次`}
                    <span className="block text-xs text-ink-muted">{formatTime(row.sent_at)}</span>
                  </Td>
                  <Td className="whitespace-nowrap text-xs">
                    {row.acked_at != null ? <>已确认<br />{formatTime(row.acked_at)}</>
                      : row.ack_deadline != null ? <>截止<br />{formatTime(row.ack_deadline)}</> : "—"}
                  </Td>
                  <Td className="whitespace-nowrap">
                    {row.status === "pending" ? (
                      <Button size="sm" type="button" aria-expanded={confirming} disabled={accepting}
                        onClick={() => { ack.reset(); select(confirming ? null : row); }}>
                        确认接收
                      </Button>
                    ) : "—"}
                  </Td>
                </tr>
                {confirming && (
                  <tr className="border-b border-rule bg-paper-sunken">
                    <td colSpan={6}>
                      <div className="flex flex-wrap items-center justify-between gap-3">
                        <p className="max-w-xl break-all text-sm">
                          确认接手告警 {row.event_id}？该告警的全部待确认通知将停止升级。
                        </p>
                        <div className="flex gap-2">
                          <Button type="button" disabled={accepting} onClick={() => select(null)}>取消</Button>
                          <Button type="button" variant="primary" disabled={accepting}
                            onClick={() => {
                              if (submitting.current || accepting) return;
                              submitting.current = true;
                              ack.mutate(row.event_id);
                            }}>
                            {ack.isPending ? "提交中…" : "确认接手并停止升级"}
                          </Button>
                        </div>
                      </div>
                    </td>
                  </tr>
                )}
              </Fragment>
            );
          })}
        </DataTable>
      )}
    </>
  );
}

const blank = { domain: "*", assignee: "", level: 1, start: "", end: "" };
type ShiftInput = Required<Pick<Shift, "domain" | "assignee" | "level" | "start_at" | "end_at">> & { channel: "im" };

function Schedule({ tenant, shifts, maxLevel }: { tenant: string; shifts: Shift[]; maxLevel: number }) {
  const cache = useQueryClient();
  const submitting = useRef(false);
  const [draft, setDraft] = useState(blank);
  const start = Date.parse(draft.start) / 1000;
  const end = Date.parse(draft.end) / 1000;
  const area = draft.domain.trim();
  const name = draft.assignee.trim();
  const existing = shifts.find(row =>
    row.domain === area && row.level === draft.level && row.start_at === start);
  const incompatible = existing && existing.channel !== "im";
  const invalidTime = !!draft.start && !!draft.end && !(end > start);
  const invalidName = address.test(name + area);
  const valid = !!area && !!name && end > start && !incompatible && !invalidName;
  const mutationKey = ["oncall", tenant, "save"];
  const saving = useIsMutating({ mutationKey }) > 0;
  const save = useMutation({
    mutationKey,
    mutationFn: async (body: ShiftInput) => {
      await request("/v1/oncall", { method: "PUT", body });
    },
    retry: false,
    onSuccess: () => setDraft(blank),
    onSettled: async () => {
      await cache.invalidateQueries({ queryKey: ["oncall", tenant] });
      submitting.current = false;
    },
  });

  function change(patch: Partial<typeof blank>) {
    save.reset();
    setDraft(previous => ({ ...previous, ...patch }));
  }

  return (
    <>
      <section className="dd-card dd-section space-y-4">
        <div>
          <h2>安排值班</h2>
          <p className="mt-1 text-sm text-ink-muted">
            时间按本机时区填写，交班时由服务器切换。群机器人由服务端预设，保存排班不会发送消息。
          </p>
        </div>
        <form className="space-y-4" onSubmit={e => {
          e.preventDefault();
          if (submitting.current || saving || !valid) return;
          submitting.current = true;
          save.mutate({ domain: area, level: draft.level, assignee: name, start_at: start, end_at: end, channel: "im" });
        }}>
          <fieldset disabled={saving} className="grid min-w-0 gap-4 sm:grid-cols-2 xl:grid-cols-3">
            <label>值班人或班组
              <input className={field} required maxLength={120} placeholder="姓名或班组名称" value={draft.assignee}
                onChange={e => change({ assignee: e.target.value })} />
            </label>
            <label>值班级别
              <select className={field} value={draft.level} onChange={e => change({ level: Number(e.target.value) })}>
                {Array.from({ length: maxLevel }, (_, i) => i + 1).map(n =>
                  <option key={n} value={n}>{level(n)}</option>)}
              </select>
            </label>
            <label>领域（* 表示全部）
              <input className={field} required maxLength={120} placeholder="如 joint_motor" value={draft.domain}
                onChange={e => change({ domain: e.target.value })} />
            </label>
            <label>开始时间
              <input className={field} type="datetime-local" required value={draft.start}
                onChange={e => change({ start: e.target.value })} />
            </label>
            <label>结束时间
              <input className={field} type="datetime-local" required value={draft.end}
                onChange={e => change({ end: e.target.value })} />
            </label>
            <div className="flex items-end">
              <Button variant="primary" type="submit" disabled={saving || !valid}>
                {saving ? "保存中…" : existing ? "更新排班" : "保存排班"}
              </Button>
            </div>
          </fieldset>
          {invalidName && <p role="alert" className="text-sm text-critical">仅填写名称和领域，请勿输入地址或密钥。</p>}
          {invalidTime && <p role="alert" className="text-sm text-critical">结束时间必须晚于开始时间。</p>}
          {existing && <p className="text-sm text-warning" role="status">
            {incompatible ? "该班次已配置其他渠道，请联系管理员调整。"
              : `同一领域、级别和开始时间已有排班，将更新 ${existing.assignee || "未署名值班人"} 的班次。`}
          </p>}
          {save.isError && <Problem error={save.error} />}
          {save.isSuccess && <p className="text-sm text-confirmed" role="status">已保存排班。</p>}
        </form>
      </section>
      <Panel title="全部排班" subtitle="一线优先。同级时段重叠时，开始时间较晚的班次优先。">
        {!shifts.length ? <QuietState icon="time">暂无排班</QuietState> : (
          <DataTable head={<>
            <Th>值班人</Th><Th>领域</Th><Th>级别</Th><Th>开始时间</Th><Th>结束时间</Th><Th>渠道</Th>
          </>}>
            {[...shifts].sort((a, b) => b.start_at - a.start_at).map(row => (
              <tr key={row.rota_id || JSON.stringify([row.domain, row.level, row.start_at])}
                className="border-b border-rule hover:bg-paper-sunken/60">
                <Td className="break-all">{row.assignee || "未记录"}</Td>
                <Td className="break-all">{domain(row.domain)}</Td>
                <Td>{level(row.level)}</Td>
                <Td className="whitespace-nowrap">{formatTime(row.start_at)}</Td>
                <Td className="whitespace-nowrap">{formatTime(row.end_at)}</Td>
                <Td>{channel(row.channel)}</Td>
              </tr>
            ))}
          </DataTable>
        )}
      </Panel>
    </>
  );
}
