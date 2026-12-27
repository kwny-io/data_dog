"use client";

import { useCallback, useEffect, useState, type ReactNode } from "react";

import { request } from "@/lib/api/client";
import {
  age, refreshSeconds, storage, type Capacity, type Collector, type OperationsSnapshot,
} from "@/lib/admin-operations";
import { ConsoleIcon } from "./ConsoleIcon";
import { PageHeading, StatGrid, ViewTabs, type Stat } from "./Workspace";
import { Badge, DataTable, EmptyState, ErrorState, SkeletonRows, Td, Th } from "./ui/primitives";

const views = [["overview", "运行总览"], ["nodes", "采集与队列"]] as const;
const statuses = {
  healthy: ["运行正常", "confirmed"],
  partial: ["数据不全", "suppressed"],
  warning: ["需关注", "warning"],
  critical: ["严重告警", "critical"],
} as const;
const states = {
  online: ["在线", "confirmed"],
  offline: ["心跳超时", "warning"],
  stopped: ["已停止", "suppressed"],
  unknown: ["心跳时间异常", "warning"],
} as const;

function useOperations() {
  const [snapshot, setSnapshot] = useState<OperationsSnapshot>();
  const [problem, setProblem] = useState<"access" | "read" | null>(null);
  const [automatic, setAutomatic] = useState(true);
  const [seconds, setSeconds] = useState(15);
  const [refreshing, setRefreshing] = useState(true);
  const [cycle, setCycle] = useState(0);
  const refresh = useCallback(() => {
    setRefreshing(true);
    setCycle((n) => n + 1);
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    // Keep credentials and session identity out of component state and query caches.
    void request<{ refresh_seconds?: number }>("/v1/admin/session", { signal })
      .then((session) => {
        if (!signal.aborted) setSeconds(refreshSeconds(session.refresh_seconds));
      })
      .catch(() => {
        if (!signal.aborted) setSeconds(15);
      });

    void request<OperationsSnapshot>("/v1/admin/operations", { signal })
      .then((next) => {
        if (signal.aborted) return;
        if (!next.ok) throw new Error("snapshot");
        setSnapshot(next);
        setProblem(null);
      })
      .catch((error: unknown) => {
        if (signal.aborted) return;
        const status = (error as { status?: number } | null)?.status;
        if (status === 401 || status === 403 || status === 404) {
          setSnapshot(undefined);
          setProblem("access");
        } else {
          setProblem("read");
        }
      })
      .finally(() => {
        if (!signal.aborted) setRefreshing(false);
      });
    return () => controller.abort();
  }, [cycle]);

  useEffect(() => {
    if (!automatic || refreshing || problem === "access") return;
    const timer = window.setTimeout(refresh, seconds * 1000);
    return () => window.clearTimeout(timer);
  }, [automatic, refreshing, problem, seconds, refresh]);

  return { snapshot, problem, automatic, setAutomatic, seconds, refreshing, refresh };
}

export function AdminOperations() {
  const { snapshot, problem, automatic, setAutomatic, seconds, refreshing, refresh } = useOperations();
  const [view, setView] = useState<(typeof views)[number][0]>("overview");
  const denied = problem === "access";
  return (
    <div className="dd-home">
      <PageHeading title="系统运维" hint="查看 API 主机资源、数据库连接和本站采集状态">
        <button type="button" className="dd-secondary" aria-pressed={automatic && !denied}
          disabled={denied} onClick={() => setAutomatic((value) => !value)}>
          <ConsoleIcon name="time" size={16} />
          {automatic && !denied ? "暂停自动刷新" : "启用自动刷新"}
        </button>
        <button type="button" className="dd-primary" disabled={refreshing} onClick={refresh}>
          <ConsoleIcon name="refresh" size={16} />
          {refreshing ? "刷新中" : "立即刷新"}
        </button>
      </PageHeading>
      <ViewTabs label="系统运维视图" items={views} active={view} onChange={setView} />
      <div className="dd-overview" aria-busy={refreshing}>
        {problem && (
          <ErrorState title={denied ? "系统运维访问受限" : "暂时无法刷新运维数据"}
            hint={denied ? "请检查管理端是否已启用，以及当前登录和角色权限。"
              : snapshot ? "下方保留上次成功读取的快照，请检查连接后重试。" : "请检查服务连接后重试。"}
            onRetry={refreshing ? undefined : refresh} />
        )}
        {!snapshot && refreshing && <section className="dd-card"><SkeletonRows /></section>}
        {snapshot && (
          <>
            <StatGrid cards={cards(snapshot)} />
            <Health data={snapshot} automatic={automatic} seconds={seconds} stale={!!problem} />
            {view === "overview"
              ? <Overview data={snapshot} showNodes={() => setView("nodes")} />
              : <Collectors fleet={snapshot.collectors} />}
          </>
        )}
      </div>
    </div>
  );
}

function usage(percent: number | null | undefined, pending = false) {
  if (percent == null) return pending ? "采样中" : "不可用";
  return <>{percent}<span className="dd-stat-unit"> %</span></>;
}

function capacityHint(value: Capacity | null) {
  return value ? "可用 " + storage(value.available_bytes) + " / " + storage(value.total_bytes)
    : "未能读取容量";
}

function cards({ cpu, memory, disk, database }: OperationsSnapshot): Stat[] {
  return [
    ["monitor", "CPU 使用率", usage(cpu.percent, cpu.pending),
      cpu.pending ? "等待下一次采样" : cpu.logical_cores ? cpu.logical_cores + " 个逻辑核心" : "核心数未知"],
    ["stack", "内存使用率", usage(memory?.percent), capacityHint(memory)],
    ["archive", "磁盘使用率", usage(disk?.percent), capacityHint(disk)],
    ["time", "数据库探测", database.available && database.latency_ms != null
      ? <>{database.latency_ms}<span className="dd-stat-unit"> ms</span></> : "不可用",
      database.available ? "连接与查询耗时" : database.latency_ms == null
        ? "请检查数据库连接" : "失败用时 " + database.latency_ms + " ms"],
  ];
}

function Health({ data, automatic, seconds, stale }: {
  data: OperationsSnapshot; automatic: boolean; seconds: number; stale: boolean;
}) {
  const [label, tone] = statuses[data.status];
  return (
    <section className="dd-card dd-section space-y-3" aria-label="运维状态">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-3">
          <h2>运维状态</h2>
          <Badge tone={stale ? "warning" : tone} dot>{stale ? "历史快照" : label}</Badge>
          <span className="text-sm text-ink-muted">{data.alerts.length} 项告警</span>
        </div>
        <p className="text-sm text-ink-muted">
          {new Date(data.at * 1000).toLocaleString("zh-CN", { hour12: false })} 更新
          {" · "}{automatic ? "每 " + seconds + " 秒刷新" : "自动刷新已暂停"}
        </p>
      </div>
      {data.alerts.length > 0 && (
        <ul className="space-y-2 text-sm">
          {data.alerts.map((item) => (
            <li key={item.code} className="flex items-start gap-2">
              <Badge tone={item.level}>{item.level === "critical" ? "严重" : "提醒"}</Badge>
              <span>{item.message}</span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function Metric({ name, children }: { name: string; children: ReactNode }) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 py-3 text-sm">
      <dt className="text-ink-muted">{name}</dt>
      <dd className="reading">{children}</dd>
    </div>
  );
}

function Overview({ data, showNodes }: { data: OperationsSnapshot; showNodes: () => void }) {
  const { process: proc, collectors: fleet, database } = data;
  const empty = !fleet ? "读取失败" : fleet.nodes.length === 0 ? "暂无节点上报" : null;
  return (
    <div className="grid min-w-0 gap-[var(--gap)] lg:grid-cols-2">
      <section className="dd-card dd-section space-y-3">
        <div className="dd-row">
          <h2>API 服务进程</h2>
          <Badge tone="primary">PID {proc.pid}</Badge>
        </div>
        <dl className="divide-y divide-rule">
          <Metric name="服务已运行">{age(proc.uptime_seconds)}</Metric>
          <Metric name="进程驻留内存">{proc.rss_bytes == null ? "不可用" : storage(proc.rss_bytes)}</Metric>
          <Metric name="累计 CPU 时间">{proc.cpu_seconds.toLocaleString("zh-CN")} 秒</Metric>
          <Metric name="Python 活动线程">{proc.python_threads}</Metric>
        </dl>
        <p className="text-sm text-ink-muted">进程数据来自本次响应的 API 实例，磁盘统计管理目录所在卷。</p>
      </section>
      <section className="dd-card dd-section space-y-3">
        <div className="dd-row">
          <h2>数据库与采集</h2>
          <div className="dd-actions">
            <button type="button" onClick={showNodes}>查看队列 <ConsoleIcon name="arrow" size={15} /></button>
          </div>
        </div>
        <dl className="divide-y divide-rule">
          <Metric name="数据库类型">
            {database.engine === "postgresql" ? "PostgreSQL" : database.engine === "sqlite" ? "SQLite" : "未知"}
          </Metric>
          <Metric name="数据库连接">
            <Badge tone={database.available ? "confirmed" : "critical"} dot>
              {database.available ? "可连接" : "连接失败"}
            </Badge>
          </Metric>
          <Metric name="在线节点 / 已上报">{empty ?? (fleet && fleet.online + " / " + fleet.nodes.length)}</Metric>
          <Metric name="在线队列待发送">
            {empty ?? (fleet?.online_backlog == null ? "无法汇总" : fleet.online_backlog.toLocaleString("zh-CN") + " 条")}
          </Metric>
        </dl>
        <p className="text-sm text-ink-muted">
          {fleet?.truncated ? "节点数仅覆盖最近 200 条心跳。" : "只汇总在线节点。心跳满 30 秒未更新或节点停止后，队列仅供历史参考。"}
        </p>
      </section>
    </div>
  );
}

function NodeRow({ node }: { node: Collector }) {
  const [label, tone] = states[node.state];
  const cache = node.used_bytes == null || node.limit_bytes == null
    ? "未上报" : storage(node.used_bytes) + " / " + storage(node.limit_bytes);
  return (
    <tr className="group border-b border-rule last:border-0">
      <Td sticky><span className="reading">{node.id}</span></Td>
      <Td><Badge tone={tone} dot>{label}</Badge></Td>
      <Td numeric>{age(node.heartbeat_age_seconds)}</Td>
      <Td numeric>{node.backlog?.toLocaleString("zh-CN") ?? "未上报"}</Td>
      <Td numeric>{node.backlog === 0 ? "无积压" : age(node.oldest_age_seconds)}</Td>
      <Td numeric>{node.quarantined?.toLocaleString("zh-CN") ?? "未上报"}</Td>
      <Td numeric>{cache}</Td>
      <Td>{node.state !== "online" ? "历史快照" : node.issues.join("、") ||
        (node.backlog == null || node.quarantined == null || node.used_bytes == null || node.limit_bytes == null
          || (node.backlog > 0 && node.oldest_age_seconds == null)
          ? "数据不全" : "无告警")}</Td>
    </tr>
  );
}

function Collectors({ fleet }: { fleet: OperationsSnapshot["collectors"] }) {
  return (
    <section className="dd-card dd-section min-w-0 space-y-4">
      <h2>采集节点与队列</h2>
      {!fleet ? (
        <EmptyState title="采集数据不可用" hint="请检查数据库连接及采集节点表的访问权限。" />
      ) : !fleet.nodes.length ? (
        <EmptyState title="本站暂无采集节点" hint="请确认采集器已启动并向本站发送心跳。" />
      ) : (
        <>
          <p className="text-sm text-ink-muted">
            节点代号已脱敏。离线节点显示最后一次上报的队列，未上报的数值保持未知。
          </p>
          <DataTable className="whitespace-nowrap" head={<>
            <Th sticky>节点代号</Th><Th>状态</Th><Th numeric>距上次心跳</Th><Th numeric>待发送</Th>
            <Th numeric>最早积压时长</Th><Th numeric>已隔离</Th><Th numeric>已用 / 配额</Th><Th>提示</Th>
          </>}>
            {fleet.nodes.map((node) => <NodeRow node={node} key={node.id} />)}
          </DataTable>
        </>
      )}
    </section>
  );
}
