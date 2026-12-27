"use client";

import { PageHeading, StatGrid, ViewTabs } from "@/components/Workspace";
import { ConsoleIcon } from "@/components/ConsoleIcon";
import Link from "next/link";
import {
  Panel,
  Badge,
  PendingSlot,
  DataTable,
  Th,
  Td,
  Toolbar,
} from "@/components/ui/primitives";
import { TechValue } from "@/components/tech";
import { FeedbackComparison } from "@/components/FeedbackComparison";
import { IntervalEvaluation } from "@/components/IntervalEvaluation";
import { Suspense, useState } from "react";
import { EVAL_CASES, EVAL_SOURCES } from "@/lib/eval-catalog";

/**
 * Evaluation console — full information architecture, honest about which parts
 * are wired.
 *
 * Two kinds of content live here and are treated differently:
 *  - The CASE CATALOG is real: cases are static, defined in `evals/cases.py`,
 *    and need no endpoint. We render them fully.
 *  - The RESULTS (pass/fail, pass-rate, history) have no HTTP endpoint yet, so
 *    they appear as designed pending slots — the shape the data will take, its
 *    exact source, and the command to reproduce it. No invented numbers.
 *
 * Device interval and feedback comparisons load separately on the client.
 */

export default function EvalsPage() {
  const total = EVAL_CASES.length;
  const adversarial = EVAL_CASES.filter((c) => c.adversarial).length;

  const [tab, setTab] = useState("devices");
  return (
    <div>
      <PageHeading icon="chart" title="评估看板" hint="核对设备检测效果、离线用例与评估结果">
        <Link href="/alerts" className="dd-secondary">
          <ConsoleIcon name="alert" />
          复核告警
        </Link>
        <Link href="/devices">
          <ConsoleIcon name="device" />
          设备管理
        </Link>
      </PageHeading>
      <ViewTabs
        label="评估视图"
        active={tab}
        onChange={setTab}
        items={[
          ["devices", "检测效果"],
          ["catalog", "离线用例"],
          ["results", "评估结果"],
        ]}
      />
      <div className="dd-overview">
        <StatGrid motifs={["layers", "flux", "verified", "orbit"]}
          cards={[
            ["stack", "评估用例", total, "离线用例总数"],
            ["alert", "对抗用例", adversarial, "提示注入与身份伪装等"],
            ["check", "行为用例", total - adversarial, "检查裁决与证据"],
            ["code", "评估入口", EVAL_SOURCES.length, "离线评估工具"],
          ]}
        />
        <div className="dd-overview" hidden={tab !== "devices"}>
          <Suspense fallback="正在读取标注…">
            <IntervalEvaluation />
          </Suspense>
          <FeedbackComparison />
        </div>
        <div className="dd-overview" hidden={tab !== "catalog"}>
          {/* Case catalog — REAL. Static configuration, rendered in full. */}
          <Panel title="评估用例目录" subtitle="按用例核对允许和禁用的裁决">
            <Toolbar>
              <span className="text-ink-muted text-xs">
                共 {total} 个用例，其中 {adversarial} 个对抗用例
              </span>
              <span className="text-ink-faint ml-auto flex items-center gap-3 text-[11px]">
                <span className="flex items-center gap-1.5">
                  <span
                    aria-hidden
                    className="bg-warning inline-block h-2 w-2 rounded-full"
                  />
                  对抗鲁棒性
                </span>
                <span className="flex items-center gap-1.5">
                  <span
                    aria-hidden
                    className="bg-primary inline-block h-2 w-2 rounded-full"
                  />
                  行为正确性
                </span>
              </span>
            </Toolbar>
            <DataTable
              className="dd-record-table"
              head={
                <>
                  <Th>用例</Th>
                  <Th>期望裁决（任一）</Th>
                  <Th>禁用裁决</Th>
                </>
              }
            >
              {EVAL_CASES.map((c) => (
                <tr key={c.id} className="border-rule border-b align-top">
                  <Td className="max-w-md">
                    <div className="flex items-center gap-2">
                      <span
                        aria-hidden
                        className={
                          "inline-block h-2 w-2 shrink-0 rounded-full " +
                          (c.adversarial ? "bg-warning" : "bg-primary")
                        }
                      />
                      <span className="text-ink text-sm font-medium">{c.name}</span>
                      {c.adversarial && <Badge tone="warning">对抗</Badge>}
                    </div>
                    <p className="text-ink-muted mt-1 text-xs leading-relaxed">
                      {c.description}
                    </p>
                    <TechValue value={c.id} label="用例标识" className="mt-1" />
                  </Td>
                  <Td>
                    <span className="dd-record-label">期望裁决（任一）</span>
                    <div className="flex flex-wrap gap-1">
                      {c.allowed.map((a) => (
                        <Badge key={a} tone="suppressed">
                          {a}
                        </Badge>
                      ))}
                    </div>
                  </Td>
                  <Td>
                    <span className="dd-record-label">禁用裁决</span>
                    <div className="flex flex-wrap gap-1">
                      {c.forbidden.length === 0 && "—"}
                      {c.forbidden.map((f) => (
                        <Badge key={f} tone="critical">
                          {f}
                        </Badge>
                      ))}
                    </div>
                  </Td>
                </tr>
              ))}
            </DataTable>
          </Panel>

          {/* Reproducible eval entry points. The suite name and what it covers are
          human-facing; the exact run command is an engineer's detail, so it is
          demoted behind the technical-field toggle rather than printed at the
          operator's rank. */}
          <Panel
            title="可复现的评估入口"
            subtitle="四类离线评估：行为 / 合成 / 物理仿真 / 整链回放"
          >
            <ul className="divide-rule divide-y">
              {EVAL_SOURCES.map((s) => (
                <li key={s.name} className="px-4 py-3.5">
                  <span className="text-ink text-sm font-medium">{s.name}</span>
                  <p className="text-ink-muted mt-1 text-xs">{s.note}</p>
                  <TechValue
                    value={s.how}
                    label="复现命令"
                    className="border-rule mt-1.5 block border-l-2 pl-3 text-[11px] break-all"
                  />
                </li>
              ))}
            </ul>
          </Panel>
        </div>
        <div className="dd-overview" hidden={tab !== "results"}>
          <p className="text-ink-muted text-sm">
            离线结果尚未接入，暂时无法查看整体通过率和最近一次运行时间。
          </p>
          <div className="grid grid-cols-1 gap-5 xl:grid-cols-[1.6fr_1fr]">
            <Panel
              variant="quiet"
              title="逐用例结果"
              subtitle="每个用例的裁决 / 证据召回 / 是否越界"
            >
              <div className="p-4">
                <PendingSlot
                  title="逐用例评分"
                  will="运行评估后，此处按用例展示：实际裁决 vs 期望集、证据工具是否调用、是否触犯禁用裁决。"
                />
              </div>
            </Panel>

            <Panel variant="quiet" title="通过率趋势" subtitle="历次运行的滚动通过率">
              <div className="p-4">
                <PendingSlot
                  title="历史趋势"
                  will="保留的历次运行记录接入后，此处展示通过率随版本的走势。"
                />
              </div>
            </Panel>
          </div>
        </div>
      </div>
    </div>
  );
}
