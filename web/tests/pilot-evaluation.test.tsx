import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { IntervalEvaluation } from "@/components/IntervalEvaluation";
import { get } from "@/lib/fleet";

vi.mock("next/navigation", () => ({ useSearchParams: () => new URLSearchParams() }));
vi.mock("@/lib/fleet", async load => ({
  ...(await load<typeof import("@/lib/fleet")>()), get: vi.fn(),
}));

it.each([false, true])("shows AI coverage for a fault with telemetry=%s", async sampled => {
  const samples = Number(sampled);
  const empty = { decided: 0, tp: 0, fp: 0, fn: 0, tn: 0, precision: null, recall: null,
    f1: null, lead_s: null, timed_hits: 0 };
  const counts = { with_samples: samples, no_samples: 1 - samples, sampled_faults: samples };
  const device = { id: "fleet.simulation.A", serial: "A", source: "simulation" };
  vi.mocked(get).mockImplementation(async path => path === "/devices"
    ? { total: 1, items: [device] }
    : {
      total: 1, paired: 0, paired_rule: empty, paired_ai: empty,
      items: [{ label_id: "a", revision: 1, component: "joint_motor.front_left_hip",
        started: 100, ended: 110, fault_at: null, kind: "fault", note: "",
        status: sampled ? "no_candidate" : "no_samples", candidates: 0,
        rule: sampled ? false : null, ai: null }],
      rule: sampled ? { ...empty, decided: 1, fn: 1, recall: 0, f1: 0 } : empty,
      runs: { successes: 0, timed: 0, priced: 0, mean_usd: null, median_ms: null },
      sample_summary: {
        fault_labels: 1,
        rule: { ...counts, decided: samples, undecided: 0, decided_faults: samples,
          decision_coverage: sampled ? 1 : null },
        ai: { ...counts, decided: 0, undecided: samples, decided_faults: 0,
          decision_coverage: sampled ? 0 : null },
        ai_undecided: { no_candidate: samples, no_report: 0, unresolved: 0 },
      },
    });
  const client = new QueryClient();
  const view = render(<QueryClientProvider client={client}><IntervalEvaluation /></QueryClientProvider>);
  const ai = await screen.findByRole("region", { name: "AI样本统计" });
  const rule = screen.getByRole("region", { name: "规则样本统计" });
  expect(screen.getByText(/不能代表现场预警精度/)).toBeInTheDocument();
  expect(screen.getByText(/单次已记录费用均值 —/)).toBeInTheDocument();
  if (sampled) {
    expect(rule).toHaveTextContent("100.0%");
    expect(ai).toHaveTextContent("0.0%");
    expect(ai).toHaveTextContent("可判 0 段 · 未决 1 段 · 无遥测 0 段");
    expect(screen.getByText(/AI 未决明细 · 无候选 1 段/)).toBeInTheDocument();
  } else {
    expect(rule).toHaveTextContent("—");
    expect(ai).toHaveTextContent("—");
    expect(ai).toHaveTextContent("未决 0 段 · 无遥测 1 段");
    expect(screen.queryByText(/AI 未决明细/)).toBeNull();
  }
  view.unmount();
  client.clear();
});
