"use client";

import { PageHeading, StatGrid, ViewTabs } from "@/components/Workspace";
import { ConsoleIcon } from "@/components/ConsoleIcon";
import Link from "next/link";
import { useMemo, useState } from "react";

import {
  Panel,
  DataTable,
  Th,
  Td,
  EmptyState,
  SkeletonRows,
  ErrorState,
  Badge,
  PendingSlot,
} from "@/components/ui/primitives";
import { TechValue } from "@/components/tech";
import { useCandidates } from "@/lib/api/queries";
import { humanize, technicalLine } from "@/lib/errors";
import { componentLabel, formatTime } from "@/lib/domain";
import { operatorName } from "@/lib/vocabulary";
import type { PageParams } from "@/lib/api/types";

/**
 * Operator control plane.
 *
 * Full information architecture. The P4 registry/audit/canary plane has no
 * endpoint yet, so its section is drawn as a designed pending slot — the shape
 * the data will take, its source, and how to run it — rather than described in
 * apologetic prose.
 *
 * What IS real and stays: the provenance actually attached to live candidates.
 * Each candidate carries `detector_provenance` ("operator_id:version"), one per
 * distinct operator that has fired. That is a truthful, derivable view.
 */

export default function OperatorsPage() {
  const [page] = useState<PageParams>({ limit: 200, offset: 0 });
  const q = useCandidates({}, page);

  const operators = useMemo(() => {
    const map = new Map<
      string,
      {
        id: string;
        version: string;
        components: Set<string>;
        count: number;
        lastWindow: string;
      }
    >();
    for (const c of q.data?.items ?? []) {
      const [id, version] = splitProvenance(c.detector_provenance);
      const key = `${id}:${version}`;
      const entry = map.get(key) ?? {
        id,
        version,
        components: new Set<string>(),
        count: 0,
        lastWindow: "",
      };
      entry.components.add(c.component_ref);
      entry.count += 1;
      if (c.window_end > entry.lastWindow) entry.lastWindow = c.window_end;
      map.set(key, entry);
    }
    return [...map.values()].sort((a, b) => b.count - a.count);
  }, [q.data]);

  const totalFired = operators.reduce((n, o) => n + o.count, 0);

  const [tab, setTab] = useState("activity");
  const items = q.data?.items;
  return (
    <div>
      <PageHeading icon="code" title="算子控制面" hint="查看算子触发情况，管理注册版本与灰度发布">
        <button type="button" onClick={() => void q.refetch()} disabled={q.isFetching}>
          <ConsoleIcon name="refresh" />
          刷新
        </button>
        <Link href="/investigate">
          <ConsoleIcon name="search" />
          查看候选
        </Link>
      </PageHeading>
      <ViewTabs
        label="算子视图"
        active={tab}
        onChange={setTab}
        items={[
          ["activity", "触发概览"],
          ["registry", "注册与灰度"],
        ]}
      />
      <div className="dd-overview" hidden={tab !== "activity"}>
        <StatGrid motifs={["orbit", "signal", "prism", "layers"]}
          cards={[
            ["code", "已触发算子", items && operators.length, "按标识与版本去重"],
            ["monitor", "触发总次数", items && totalFired, "当前候选样本"],
            [
              "device",
              "涉及部件",
              items && new Set(items.map((c) => c.component_ref)).size,
              "按部件标识去重",
            ],
            [
              "chart",
              "单项最高触发",
              items && (operators[0]?.count ?? 0),
              "同一算子版本",
            ],
          ]}
        />
        {/* Real, derivable table. */}
        <Panel
          title="触发过的算子"
          subtitle={
            q.data
              ? `统计 ${q.data.items.length} 条候选中的触发记录，最多读取 200 条`
              : q.isError
                ? "读取失败"
                : "加载中"
          }
        >
          {q.isPending ? (
            <SkeletonRows rows={4} />
          ) : q.isError ? (
            <ErrorState
              {...humanize(q.error)}
              technical={technicalLine(q.error)}
              onRetry={() => q.refetch()}
            />
          ) : operators.length === 0 ? (
            <EmptyState
              title="暂无算子触发记录"
              hint="当候选产生时，其检测算子的溯源信息会记录在这里。先在仪表盘确认服务收到了日志。"
            />
          ) : (
            <>
              <DataTable
                className="dd-record-table"
                head={
                  <>
                    <Th sticky>算子</Th>
                    <Th>版本</Th>
                    <Th numeric>触发次数</Th>
                    <Th>涉及部件</Th>
                    <Th>最近窗口</Th>
                  </>
                }
              >
                {operators.map((op) => (
                  <tr
                    key={`${op.id}:${op.version}`}
                    className="group border-rule border-b"
                  >
                    <Td sticky className="max-w-72">
                      <span className="text-ink text-sm">{operatorName(op.id)}</span>
                      <TechValue value={op.id} label="算子标识" className="ml-1.5" />
                    </Td>
                    <Td className="whitespace-nowrap">
                      <span className="dd-record-label">版本</span>
                      {op.version === "—" ? (
                        "—"
                      ) : (
                        <Badge tone="primary">v{op.version}</Badge>
                      )}
                    </Td>
                    <Td numeric>
                      <span className="dd-record-label">触发次数</span>
                      <div className="dd-breakdown">
                        <span aria-hidden>
                          <i style={{ width: (100 * op.count) / totalFired + "%" }} />
                        </span>
                        {op.count}
                      </div>
                    </Td>
                    <Td className="min-w-44">
                      <span className="dd-record-label">涉及部件</span>
                      <span className="text-ink-muted text-xs">
                        {[...op.components].map((c) => componentLabel(c)).join("、")}
                      </span>
                    </Td>
                    <Td>
                      <span className="dd-record-label">最近窗口</span>
                      <span className="reading text-ink-muted text-xs whitespace-nowrap">
                        {formatTime(op.lastWindow || null)}
                      </span>
                    </Td>
                  </tr>
                ))}
              </DataTable>
            </>
          )}
        </Panel>
      </div>
      <div hidden={tab !== "registry"}>
        {/* P4 plane: designed IA, standing by for the endpoint. Quiet, because
          nothing in it is real yet — the table above is what this page is for. */}
        <Panel
          variant="quiet"
          title="算子注册与灰度"
          subtitle="注册算子总数、变更审计与发布记录尚未接入"
        >
          <div className="grid grid-cols-1 gap-3 p-4 md:grid-cols-3">
            <PendingSlot
              title="算子注册表"
              will="全部注册算子及其规则、版本与启停状态。当前仅能显示实际触发过的算子。"
            />
            <PendingSlot
              title="变更审计"
              will="每次算子增删改的操作者、时间与 diff。"
            />
            <PendingSlot
              title="灰度发布"
              will="按设备/租户切分的灰度比例与生效范围。"
            />
          </div>
        </Panel>
      </div>
    </div>
  );
}

function splitProvenance(p: string): [string, string] {
  if (!p) return ["（无溯源信息）", "—"];
  const idx = p.lastIndexOf(":");
  if (idx < 0) return [p, "—"];
  return [p.slice(0, idx), p.slice(idx + 1)];
}
