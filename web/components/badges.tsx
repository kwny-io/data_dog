"use client";

import { Badge } from "@/components/ui/primitives";
import { TechValue } from "@/components/tech";
import {
  ALERT_STATE_STYLE,
  DISPOSITION_LABEL,
  HYPOTHESIS_STATUS_LABEL,
  SEVERITY_LABEL,
  TONE_CLASS,
  dispositionTone,
  severityTone,
  type Tone,
} from "@/lib/domain";
import type { AlertSeverity, AlertState, Disposition, SeverityHint } from "@/lib/api/types";
import clsx from "clsx";

/**
 * StateBox — the state/severity marker, drawn in the same language as the
 * state-machine node: a squared, tone-bordered plate rather than a pill. The
 * box is the console's "this is a classified value" shape, so a state reads the
 * same whether it sits on the machine or in a table row.
 */
function StateBox({
  tone,
  children,
  tech,
  techLabel,
}: {
  tone: Tone;
  children: React.ReactNode;
  tech?: string;
  techLabel?: string;
}) {
  const c = TONE_CLASS[tone];
  return (
    <span
      className={clsx(
        "inline-flex items-center gap-1.5 rounded-[var(--radius-token)] border px-2 py-0.5 text-xs font-semibold",
        c.border,
        c.text,
      )}
    >
      {children}
      {tech && <TechValue value={tech} label={techLabel} />}
    </span>
  );
}

export function SeverityBadge({ severity }: { severity: SeverityHint | AlertSeverity | string }) {
  return (
    <StateBox tone={severityTone(severity)} tech={severity} techLabel="严重度枚举">
      {SEVERITY_LABEL[severity] ?? severity}
    </StateBox>
  );
}

export function AlertStateBadge({ state }: { state: AlertState }) {
  const s = ALERT_STATE_STYLE[state];
  return (
    <StateBox tone={s.tone} tech={state} techLabel="状态枚举">
      {s.zh}
    </StateBox>
  );
}

export function DispositionBadge({ disposition }: { disposition: Disposition | string }) {
  return (
    <Badge tone={dispositionTone(disposition)}>
      {DISPOSITION_LABEL[disposition as Disposition] ?? disposition}
    </Badge>
  );
}

/** 候选的自动分诊状态。
 *
 * 为什么"没有 job"也要画出来：自动分诊最多隔 20 秒扫一轮，这期间候选已经落库
 * 但 job 还没建。什么都不显示的话，注入故障后头 20 秒的调查台和"没检测到"
 * 长得一模一样——这正是要修的那个印象。写"未调查"是诚实的：要么还在排队，
 * 要么已经超出自动分诊的时间窗（历史候选不会被追溯调查）。
 */
const TRIAGE_STYLE: Record<
  "none" | "pending" | "running" | "succeeded" | "failed" | "cancelled",
  { zh: string; tone: Tone; tech: string }
> = {
  none: { zh: "未调查", tone: "suppressed", tech: "no_job" },
  pending: { zh: "系统排队中", tone: "primary", tech: "pending" },
  running: { zh: "系统调查中", tone: "primary", tech: "running" },
  succeeded: { zh: "已出报告", tone: "confirmed", tech: "succeeded" },
  failed: { zh: "调查失败", tone: "critical", tech: "failed" },
  cancelled: { zh: "调查已取消", tone: "suppressed", tech: "cancelled" },
};

export function TriageBadge({ status }: { status?: string | null }) {
  const key = (status ?? "none") as keyof typeof TRIAGE_STYLE;
  const s = TRIAGE_STYLE[key] ?? TRIAGE_STYLE.none;
  const busy = key === "pending" || key === "running";
  return (
    <span
      className={clsx(
        "inline-flex shrink-0 items-center gap-1 rounded-[var(--radius-token)] border px-2 py-0.5 text-xs font-semibold",
        TONE_CLASS[s.tone].border,
        TONE_CLASS[s.tone].text,
        busy && TONE_CLASS[s.tone].bg,
      )}
      title={s.tech}
    >
      {busy && (
        <span
          aria-hidden
          className={clsx("size-1.5 animate-pulse rounded-full", TONE_CLASS[s.tone].text)}
          style={{ backgroundColor: "currentColor" }}
        />
      )}
      {s.zh}
    </span>
  );
}

export function HypothesisStatusBadge({ status }: { status: string }) {
  const tone: Tone =
    status === "supported" ? "confirmed" : status === "unsupported" ? "critical" : "warning";
  return (
    <span className={clsx("text-xs font-medium", TONE_CLASS[tone].text)}>
      {HYPOTHESIS_STATUS_LABEL[status] ?? status}
    </span>
  );
}
