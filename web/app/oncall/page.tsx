"use client";

import { useMemo, useState } from "react";
import clsx from "clsx";

import {
  Badge,
  Button,
  EmptyState,
  ErrorState,
  MetricTile,
  Panel,
  SkeletonRows,
} from "@/components/ui/primitives";
import { HScroll } from "@/components/ui/hscroll";
import {
  useDeleteOncall,
  useNotifyStatus,
  useOncall,
  usePutOncall,
  useTestNotify,
} from "@/lib/api/queries";
import { humanize, technicalLine } from "@/lib/errors";
import { formatTime } from "@/lib/domain";
import type { NotifyChannel, RotaEntry } from "@/lib/api/types";

/**
 * 值班与通知。
 *
 * 这一页只回答一个问题：**「告警现在真的会通知到人吗？如果没有，卡在哪一环？」**
 *
 * 布局是自上而下的三条带：
 *   1. 结论带 —— 唯一的重心。一句话说清就绪与否，以及为什么；
 *   2. 通道带 —— 三个可选的对外通道，各自"配没配 / 点一下真发一条"；
 *   3. 排班带 —— 未来七天的泳道图 + 新增排班表单。
 *
 * 为什么排班画成泳道而不是表格：表格能列出"我排了哪些班"，但排不出"两班撞在
 * 一起"。而解析规则是"同级取最晚 start"，撞班时实际生效的是哪一条，从表格上
 * 看不出来。泳道按级别分行、重叠自动错开，撞与被覆盖一眼可见。
 */

const WINDOW_DAYS = 7;
const DAY_MS = 86_400_000;

const CHANNEL_LABEL: Record<string, string> = {
  im: "群机器人",
  email: "邮件",
  webhook: "Webhook",
};

export default function OncallPage() {
  const status = useNotifyStatus();
  const oncall = useOncall();

  return (
    <div className="apple-ui stagger space-y-5">
      <header>
        <h1 className="text-lg font-semibold text-ink">值班与通知</h1>
        <p className="mt-1 text-sm text-ink-muted">
          排班决定告警发给谁；每个通道各自可选接入，不配置就不外发。
        </p>
      </header>

      <ReadinessBand
        status={status.data}
        isPending={status.isPending}
        isError={status.isError}
        error={status.error}
        onRetry={() => status.refetch()}
      />

      <ChannelBand status={status.data} />

      <RotaBand
        items={oncall.data?.items ?? []}
        resolved={oncall.data?.resolved ?? null}
        isPending={oncall.isPending}
        isError={oncall.isError}
        error={oncall.error}
        maxLevel={status.data?.max_level ?? 3}
        onRetry={() => oncall.refetch()}
      />
    </div>
  );
}

/* ------------------------------------------------------------- 结论带 */

function ReadinessBand({
  status,
  isPending,
  isError,
  error,
  onRetry,
}: {
  status: import("@/lib/api/types").NotifyStatus | undefined;
  isPending: boolean;
  isError: boolean;
  error: unknown;
  onRetry: () => void;
}) {
  return (
    <Panel
      title="通知链路"
      subtitle="开关、升级进程、生效排班与通道配置——四者共同决定告警能否送达"
      actions={
        status && (
          <Badge tone={status.ready ? "confirmed" : "warning"} dot filled>
            {status.ready ? "就绪" : "未就绪"}
          </Badge>
        )
      }
    >
      {isPending ? (
        <SkeletonRows rows={3} />
      ) : isError || !status ? (
        <ErrorState
          {...humanize(error)}
          technical={technicalLine(error)}
          onRetry={onRetry}
        />
      ) : (
        <div className="space-y-4 px-4 py-4">
          <div className="grid grid-cols-1 items-end gap-5 xl:grid-cols-[auto_1fr]">
            <MetricTile
              hero
              label="链路状态"
              value={status.ready ? "会送达" : "不会送达"}
              tone={status.ready ? "confirmed" : "critical"}
              hint={status.reason || "开关开着、有人在值班、通道也配齐了"}
            />
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <MetricTile
                label="派发开关"
                value={status.enabled ? "开" : "关"}
                tone={status.enabled ? "confirmed" : "critical"}
                hint="DD_NOTIFY_ENABLED"
              />
              <MetricTile
                label="升级扫描"
                value={status.sweeper_alive ? "运行中" : "未运行"}
                tone={status.sweeper_alive ? "confirmed" : "critical"}
                hint={
                  status.sweeper_alive
                    ? `每 ${status.sweep_interval_s}s 扫一轮`
                    : "超时告警不会自动升级"
                }
              />
              <MetricTile
                label="生效排班"
                value={status.rota_active}
                hint={`共 ${status.rota_total} 条，其中此刻生效 ${status.rota_active} 条`}
                tone={status.rota_active > 0 ? "primary" : "warning"}
              />
              <MetricTile
                label="最高升级级"
                value={`L${status.max_level}`}
                hint={slaLine(status.sla_s)}
              />
            </div>
          </div>

          {status.rota_problems.length > 0 && (
            <ul className="space-y-1.5 rounded-[var(--radius-token)] border border-warning/40 bg-warning-soft/40 px-3 py-2.5">
              {status.rota_problems.map((p) => (
                <li key={p.rota_id} className="text-sm text-ink">
                  <span className="font-medium">{p.assignee || "(未署名)"}</span>
                  <span className="text-ink-muted"> · {p.problem}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </Panel>
  );
}

function slaLine(sla: Record<string, number>): string {
  const parts = Object.entries(sla)
    .sort(([a], [b]) => Number(a) - Number(b))
    .map(([lv, s]) => `L${lv} ${formatDuration(s)}`);
  return parts.length ? `确认时限 ${parts.join(" / ")}` : "";
}

function formatDuration(s: number): string {
  if (s < 60) return `${Math.round(s)}s`;
  if (s < 3600) return `${Math.round(s / 60)}m`;
  return `${(s / 3600).toFixed(1)}h`;
}

/* ------------------------------------------------------------- 通道带 */

function ChannelBand({
  status,
}: {
  status: import("@/lib/api/types").NotifyStatus | undefined;
}) {
  const test = useTestNotify();
  const pendingChannel = test.isPending ? test.variables?.channel : undefined;

  return (
    <Panel
      title="通知通道"
      subtitle="可选接入：不配就不发。配好后点「发送测试」当场验证，不用猜"
    >
      {!status ? (
        <SkeletonRows rows={2} />
      ) : (
        <div className="grid grid-cols-1 gap-3 px-4 py-4 md:grid-cols-3">
          {status.channels.map((ch) => (
            <ChannelCard
              key={ch.channel}
              channel={ch.channel as NotifyChannel}
              label={ch.label}
              configured={ch.configured}
              hint={ch.hint}
              testing={pendingChannel === ch.channel}
              result={test.data?.channel === ch.channel ? test.data : undefined}
              error={
                test.isError && test.variables?.channel === ch.channel
                  ? humanize(test.error).title
                  : undefined
              }
              onTest={(target) =>
                test.mutate({ channel: ch.channel, target: target || undefined })
              }
            />
          ))}
        </div>
      )}
    </Panel>
  );
}

function ChannelCard({
  channel,
  label,
  configured,
  hint,
  testing,
  result,
  error,
  onTest,
}: {
  channel: NotifyChannel;
  label: string;
  configured: boolean;
  hint: string;
  testing: boolean;
  result?: import("@/lib/api/types").NotifyTestResult;
  error?: string;
  onTest: (target: string) => void;
}) {
  // 邮件和 Webhook 的"目标"不是全局配置，只能现填一个地址来验通。
  // IM 的地址带 token，存在环境变量里——界面**不提供输入框**，也就无从泄露。
  const needsTarget = channel !== "im";
  const [target, setTarget] = useState("");

  return (
    <div className="flex flex-col gap-2 rounded-[var(--radius-token)] border border-rule bg-panel/40 px-3 py-3">
      <div className="flex items-center justify-between gap-2">
        <span className="text-sm font-medium text-ink">{label}</span>
        <Badge tone={configured ? "confirmed" : "suppressed"} dot filled>
          {configured ? "已配置" : "未配置"}
        </Badge>
      </div>

      {hint && <p className="text-xs text-ink-faint">{hint}</p>}

      {needsTarget && (
        <input
          type="text"
          value={target}
          onChange={(e) => setTarget(e.target.value)}
          aria-label={`${label} 测试目标`}
          placeholder={channel === "email" ? "收件地址" : "https://…"}
          className="w-full rounded-[var(--radius-token)] border border-rule-strong bg-panel/70 px-2 py-1 text-sm text-ink placeholder:text-ink-faint focus:border-primary focus:outline-none"
        />
      )}

      <div className="flex items-center gap-2">
        <Button
          size="sm"
          // 未配置的通道点了必然失败——不是"试试看"，是注定报错。禁用并让上面那行
          // hint 说清要设哪个变量，比让人点一下再读到一条错误更有用。
          disabled={testing || !configured || (needsTarget && !target.trim())}
          // 禁用必须说清原因，否则按钮看起来只是坏了。三种情况各给一句：
          // 通道没配 / 缺测试目标 / 正在发。
          title={
            !configured
              ? `先配置 ${hint} 再测试`
              : needsTarget && !target.trim()
                ? channel === "email"
                  ? "先填收件地址"
                  : "先填一个回调 URL"
                : undefined
          }
          onClick={() => onTest(target.trim())}
        >
          {testing ? "发送中…" : "发送测试"}
        </Button>
        {result && (
          <span
            className={clsx(
              "text-xs",
              result.ok ? "text-confirmed" : "text-critical",
            )}
          >
            {result.ok ? `已送达${result.receipt ? `（${result.receipt}）` : ""}` : result.detail}
          </span>
        )}
        {error && <span className="text-xs text-critical">{error}</span>}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------- 排班带 */

function RotaBand({
  items,
  resolved,
  isPending,
  isError,
  error,
  maxLevel,
  onRetry,
}: {
  items: RotaEntry[];
  resolved: RotaEntry | null;
  isPending: boolean;
  isError: boolean;
  error: unknown;
  maxLevel: number;
  onRetry: () => void;
}) {
  const [selected, setSelected] = useState<string | null>(null);
  const del = useDeleteOncall();

  const now = useMemo(() => Math.floor(Date.now() / 1000), []);
  const windowStart = now;
  const windowEnd = now + WINDOW_DAYS * 86_400;

  const levels = useMemo(() => {
    const set = new Set<number>();
    for (let lv = 1; lv <= maxLevel; lv += 1) set.add(lv);
    for (const e of items) set.add(e.level);
    return [...set].sort((a, b) => a - b);
  }, [items, maxLevel]);

  const picked = items.find((e) => e.rota_id === selected) ?? null;

  return (
    <Panel
      title="排班"
      subtitle={`未来 ${WINDOW_DAYS} 天。重叠的班会错行显示——同级重叠时，实际生效的是「最晚开始」的那一条`}
      actions={
        <Button size="sm" onClick={onRetry} disabled={isPending}>
          {isPending ? "刷新中…" : "刷新"}
        </Button>
      }
    >
      <div className="space-y-4 px-4 py-4">
        <div className="flex flex-wrap items-center gap-3 text-sm">
          <span className="text-ink-muted">此刻值班：</span>
          {resolved ? (
            <span className="flex items-center gap-2">
              <Badge tone="confirmed" dot filled>
                L{resolved.level}
              </Badge>
              <span className="font-medium text-ink">{resolved.assignee || "(未署名)"}</span>
              <span className="text-ink-faint">
                {resolved.domain === "*" ? "全部领域" : resolved.domain} ·{" "}
                {CHANNEL_LABEL[resolved.channel] ?? resolved.channel}
              </span>
            </span>
          ) : (
            <span className="text-critical">
              无人值班——此时产生的告警只落库，不会通知任何人
            </span>
          )}
        </div>

        {isPending ? (
          <SkeletonRows rows={4} />
        ) : isError ? (
          <ErrorState
            {...humanize(error)}
            technical={technicalLine(error)}
            onRetry={onRetry}
          />
        ) : items.length === 0 ? (
          <EmptyState
            title="还没有任何排班"
            hint="在下方添加第一条。没有排班时，告警不会发给任何人——这是失败关闭，不是故障。"
          />
        ) : (
          <>
            <RotaTimeline
              items={items}
              levels={levels}
              windowStart={windowStart}
              windowEnd={windowEnd}
              selected={selected}
              onSelect={(id) => setSelected(id === selected ? null : id)}
            />

            {picked && (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-[var(--radius-token)] border border-rule-strong bg-paper-sunken/60 px-3 py-2">
                <span className="text-sm text-ink">
                  <span className="font-medium">{picked.assignee || "(未署名)"}</span>
                  <span className="text-ink-muted">
                    {" "}
                    · L{picked.level} · {picked.domain === "*" ? "全部领域" : picked.domain} ·{" "}
                    {formatTime(picked.start_at)} → {formatTime(picked.end_at)} ·{" "}
                    {CHANNEL_LABEL[picked.channel] ?? picked.channel}
                    {picked.target ? ` → ${picked.target}` : ""}
                  </span>
                </span>
                <Button
                  size="sm"
                  variant="danger"
                  disabled={del.isPending}
                  onClick={() => {
                    del.mutate(picked.rota_id, {
                      onSuccess: () => setSelected(null),
                    });
                  }}
                >
                  {del.isPending ? "删除中…" : "删除这条"}
                </Button>
              </div>
            )}
          </>
        )}

        <RotaForm />

        {del.isError && (
          <p className="text-sm text-critical">{humanize(del.error).title}</p>
        )}
      </div>
    </Panel>
  );
}

/**
 * 泳道图：一行一个级别，横向是时间。
 *
 * 同一行里时间重叠的条目会**自动错开到子行**——这正是这个图存在的理由：
 * 表格列得再清楚，也列不出"这两班撞了"。当前时刻是一条竖线。
 */
function RotaTimeline({
  items,
  levels,
  windowStart,
  windowEnd,
  selected,
  onSelect,
}: {
  items: RotaEntry[];
  levels: number[];
  windowStart: number;
  windowEnd: number;
  selected: string | null;
  onSelect: (rotaId: string) => void;
}) {
  const span = windowEnd - windowStart;
  const pct = (t: number) => ((t - windowStart) / span) * 100;

  const days = Array.from({ length: WINDOW_DAYS }, (_, i) => windowStart + i * 86_400);

  return (
    <div className="rounded-[var(--radius-token)] border border-rule bg-panel/40">
      <HScroll fadeClassName="from-panel">
        <div className="min-w-[720px] px-3 pb-3 pt-2">
          {/* 时间刻度 */}
          <div className="relative mb-1 ml-16 h-5 border-b border-rule">
            {days.map((d, i) => (
              <span
                key={d}
                className="reading absolute -translate-x-1/2 text-[10px] text-ink-faint"
                style={{ left: `${pct(d)}%` }}
              >
                {i === 0 ? "现在" : formatDay(d)}
              </span>
            ))}
          </div>

          {levels.map((lv) => {
            const row = items.filter((e) => e.level === lv);
            const lanes = packLanes(row);
            const laneCount = Math.max(1, ...lanes.map((l) => l.lane + 1));
            return (
              <div key={lv} className="relative flex border-b border-rule/60 py-1.5 last:border-b-0">
                <div className="w-16 shrink-0 pr-2 pt-0.5 text-right">
                  <span className="text-xs font-medium text-ink-muted">L{lv}</span>
                </div>
                <div
                  className="relative flex-1"
                  style={{ height: `${laneCount * 22}px` }}
                >
                  {/* 当前时刻竖线：泳道里所有班次都是相对它的"未来" */}
                  <span
                    aria-hidden
                    className="pointer-events-none absolute inset-y-0 left-0 w-px bg-spec-violet/50"
                  />
                  {lanes.map(({ entry, lane }) => {
                    const s = Math.max(entry.start_at, windowStart);
                    const e = Math.min(entry.end_at, windowEnd);
                    if (e <= s) return null;
                    const active = selected === entry.rota_id;
                    return (
                      <button
                        key={entry.rota_id}
                        type="button"
                        onClick={() => onSelect(entry.rota_id)}
                        title={`${entry.assignee || "(未署名)"} · ${formatTime(entry.start_at)} → ${formatTime(entry.end_at)}`}
                        className={clsx(
                          "absolute h-[18px] overflow-hidden rounded-[3px] border px-1.5 text-left text-[10px] leading-[16px] transition-colors",
                          active
                            ? "border-primary bg-primary-soft text-primary"
                            : "border-rule-strong bg-paper-sunken text-ink-muted hover:border-spec-cyan hover:text-ink",
                        )}
                        style={{
                          left: `${pct(s)}%`,
                          width: `calc(${pct(e) - pct(s)}% - 2px)`,
                          top: `${lane * 22}px`,
                        }}
                      >
                        <span className="truncate">
                          {entry.assignee || "(未署名)"}
                          {entry.domain !== "*" && (
                            <span className="text-ink-faint"> · {entry.domain}</span>
                          )}
                        </span>
                      </button>
                    );
                  })}
                </div>
              </div>
            );
          })}
        </div>
      </HScroll>
    </div>
  );
}

/** 贪心装箱：把重叠的条目塞进不同的子行。返回每条所在的子行号。 */
function packLanes(entries: RotaEntry[]): { entry: RotaEntry; lane: number }[] {
  const sorted = [...entries].sort((a, b) => a.start_at - b.start_at);
  const laneEnds: number[] = [];
  return sorted.map((entry) => {
    let lane = laneEnds.findIndex((end) => end <= entry.start_at);
    if (lane === -1) {
      lane = laneEnds.length;
      laneEnds.push(entry.end_at);
    } else {
      laneEnds[lane] = entry.end_at;
    }
    return { entry, lane };
  });
}

function formatDay(epochS: number): string {
  return new Date(epochS * 1000).toLocaleDateString("zh-CN", {
    month: "numeric",
    day: "numeric",
  });
}

/* ------------------------------------------------------------- 新增表单 */

function toLocalInput(epochS: number): string {
  const d = new Date(epochS * 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function fromLocalInput(v: string): number | null {
  const ms = new Date(v).getTime();
  return Number.isFinite(ms) ? Math.floor(ms / 1000) : null;
}

function RotaForm() {
  const put = usePutOncall();
  const startDefault = useMemo(() => {
    // 从整点开始：排班是按小时看的东西，多出来的分钟只会让人反复改
    const now = Date.now();
    const hour = Math.floor(now / 3_600_000) * 3_600_000;
    return hour;
  }, []);

  const [domain, setDomain] = useState("*");
  const [level, setLevel] = useState(1);
  const [assignee, setAssignee] = useState("");
  const [start, setStart] = useState(toLocalInput(startDefault / 1000));
  const [end, setEnd] = useState(toLocalInput(startDefault / 1000 + 8 * 3600));
  const [channel, setChannel] = useState<NotifyChannel>("im");
  const [target, setTarget] = useState("");
  const [localError, setLocalError] = useState("");

  const needsTarget = channel !== "im";

  function submit(e: React.FormEvent) {
    e.preventDefault();
    setLocalError("");
    const s = fromLocalInput(start);
    const en = fromLocalInput(end);
    if (!assignee.trim()) return setLocalError("值班人不能为空——空署名的班发出去没人知道找谁");
    if (s === null || en === null) return setLocalError("开始/结束时间格式不对");
    if (en <= s) return setLocalError("结束时间必须晚于开始时间");
    if (needsTarget && !target.trim()) {
      return setLocalError(
        channel === "email" ? "邮件通道需要填收件地址" : "Webhook 通道需要填目标地址",
      );
    }
    put.mutate(
      {
        domain: domain.trim() || "*",
        level,
        assignee: assignee.trim(),
        start_at: s,
        end_at: en,
        channel,
        target: target.trim(),
      },
      {
        onSuccess: () => {
          setTarget("");
          setLocalError("");
        },
      },
    );
  }

  return (
    <form
      onSubmit={submit}
      className="rounded-[var(--radius-token)] border border-rule bg-paper-sunken/40 px-3 py-3"
    >
      <h3 className="text-xs font-semibold uppercase tracking-wide text-ink-muted">
        新增排班
      </h3>
      <p className="mt-0.5 text-[11px] text-ink-faint">
        同一「领域 + 级别 + 开始时间」重复提交会覆盖同一条，不会排出两份班。
      </p>

      <div className="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-4">
        <Field label="领域">
          <input
            value={domain}
            onChange={(e) => setDomain(e.target.value)}
            placeholder="* 或 joint_motor"
            className={inputCls}
          />
        </Field>
        <Field label="级别">
          <select
            value={level}
            onChange={(e) => setLevel(Number(e.target.value))}
            className={inputCls}
          >
            <option value={1}>L1 一线</option>
            <option value={2}>L2 二级</option>
            <option value={3}>L3 三级</option>
          </select>
        </Field>
        <Field label="值班人">
          <input
            value={assignee}
            onChange={(e) => setAssignee(e.target.value)}
            placeholder="alice / 现场班"
            className={inputCls}
          />
        </Field>
        <Field label="通道">
          <select
            value={channel}
            onChange={(e) => setChannel(e.target.value as NotifyChannel)}
            className={inputCls}
          >
            <option value="im">群机器人</option>
            <option value="email">邮件</option>
            <option value="webhook">Webhook</option>
          </select>
        </Field>
        <Field label="开始">
          <input
            type="datetime-local"
            value={start}
            onChange={(e) => setStart(e.target.value)}
            className={inputCls}
          />
        </Field>
        <Field label="结束">
          <input
            type="datetime-local"
            value={end}
            onChange={(e) => setEnd(e.target.value)}
            className={inputCls}
          />
        </Field>
        <Field
          label="目标"
          hint={
            channel === "im"
              ? "可留空，留空则用 DD_IM_WEBHOOK_URL"
              : channel === "email"
                ? "收件地址（必填）"
                : "回调 URL（必填）"
          }
          className="sm:col-span-2"
        >
          <input
            value={target}
            onChange={(e) => setTarget(e.target.value)}
            placeholder={channel === "im" ? "（留空用环境变量）" : ""}
            className={inputCls}
          />
        </Field>
      </div>

      <div className="mt-3 flex flex-wrap items-center gap-3">
        <Button type="submit" variant="primary" size="sm" disabled={put.isPending}>
          {put.isPending ? "保存中…" : "保存排班"}
        </Button>
        {localError && <span className="text-xs text-critical">{localError}</span>}
        {put.isError && (
          <span className="text-xs text-critical">{humanize(put.error).title}</span>
        )}
        {put.isSuccess && <span className="text-xs text-confirmed">已保存</span>}
      </div>
    </form>
  );
}

const inputCls =
  "w-full rounded-[var(--radius-token)] border border-rule-strong bg-panel/70 px-2 py-1 text-sm text-ink placeholder:text-ink-faint focus:border-primary focus:outline-none";

function Field({
  label,
  hint,
  className,
  children,
}: {
  label: string;
  hint?: string;
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <label className={clsx("block", className)}>
      <span className="mb-0.5 block text-[11px] text-ink-faint">
        {label}
        {hint && <span className="ml-1 text-ink-faint/80">{hint}</span>}
      </span>
      {children}
    </label>
  );
}
