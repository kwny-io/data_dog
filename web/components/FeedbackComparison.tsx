"use client";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api/client";
import { QuietState } from "./Workspace";
import { Panel } from "./ui/primitives";

export function FeedbackComparison() {
  const q = useQuery({
    queryKey: ["feedback", "comparison"],
    queryFn: ({ signal }) => api.feedbackStats(signal),
    refetchInterval: 30000,
  });
  const labels = new Map<string, { fault: boolean; ai: string }>();
  for (const r of q.data?.rows ?? []) {
    if (
      !r.threshold_hit ||
      !r.agent_disposition ||
      !["confirmed", "false_positive", "repaired"].includes(r.kind)
    )
      continue;
    labels.set(r.event_id, {
      fault: r.kind !== "false_positive",
      ai: r.agent_disposition,
    });
  }
  const rows = Array.from(labels.values());
  const binary = rows.filter((x) => x.ai === "confirmed" || x.ai === "rejected");
  const baseFP = binary.filter((x) => !x.fault).length;
  const aiFP = binary.filter((x) => !x.fault && x.ai === "confirmed").length;
  const aiFN = binary.filter((x) => x.fault && x.ai === "rejected").length;
  return (
    <Panel
      title="规则触发与 AI 复核对比"
      subtitle="仅统计命中检测规则且有人工标签的告警，每个事件取最近一次有效反馈"
    >
      <div className="space-y-3 p-4 text-sm">
        {q.isError ? (
          "反馈读取失败"
        ) : q.isPending ? (
          "正在读取反馈"
        ) : !rows.length ? (
          <QuietState icon="chart">暂无可比较样本。复核告警或录入维修结果后再查看。</QuietState>
        ) : (
          <>
            <p>
              {rows.length} 条有标签 · {binary.length} 条可直接对比 ·{" "}
              {rows.length - binary.length} 条 AI 未明确判定
            </p>
            {!!binary.length && (
              <table className="w-full text-left">
                <thead>
                  <tr>
                    <th>策略</th>
                    <th>判对</th>
                    <th>误报</th>
                    <th>漏判</th>
                  </tr>
                </thead>
                <tbody>
                  <tr>
                    <td>规则命中即报</td>
                    <td>{binary.length - baseFP}</td>
                    <td>{baseFP}</td>
                    <td>—</td>
                  </tr>
                  <tr>
                    <td>AI 确认或排除</td>
                    <td>{binary.length - aiFP - aiFN}</td>
                    <td>{aiFP}</td>
                    <td>{aiFN}</td>
                  </tr>
                </tbody>
              </table>
            )}
          </>
        )}
        <p className="text-ink-muted text-xs">
          未触发告警的数据没有人工标签，无法估算设备总体漏报率。确认故障与已修复计为真，标记误报计为假。
        </p>
      </div>
    </Panel>
  );
}
