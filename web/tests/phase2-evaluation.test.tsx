import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { IntervalEvaluation } from "@/components/IntervalEvaluation";
import { get } from "@/lib/fleet";

vi.mock("next/navigation", () => ({ useSearchParams: () => new URLSearchParams() }));
vi.mock("@/lib/fleet", async load => ({
  ...(await load<typeof import("@/lib/fleet")>()), get: vi.fn(),
}));

const empty = {
  tp: 0, fp: 0, tn: 0, fn: 0, decided: 0, precision: null, recall: null, f1: null,
  timed_hits: 0, lead_s: null,
};
const noData = {
  ...empty, decided_normals: 0, decided_faults: 0, false_positive_rate: null,
  false_negative_rate: null, normal_label_union_s: 0, fp_per_24h_normal_label: null,
};

function display(report: object) {
  const device = { id: "fleet.simulation.A", serial: "A", source: "simulation" };
  vi.mocked(get).mockImplementation(async path => path === "/devices"
    ? { total: 1, items: [device] }
    : { total: 0, items: [], paired: 0,
        runs: { successes: 0, timed: 0, priced: 0, mean_usd: null, median_ms: null },
        ...report });
  const client = new QueryClient();
  const view = render(<QueryClientProvider client={client}><IntervalEvaluation /></QueryClientProvider>);
  return () => { view.unmount(); client.clear(); };
}

function values(table: HTMLElement, name: RegExp) {
  const row = within(table).getByRole("row", { name });
  return within(row).getAllByRole("cell").map(cell => cell.textContent);
}

it("displays per-scope denominators, time-normalized errors and traceable interval results", async () => {
  const rule = {
    tp: 4, fp: 2, tn: 0, fn: 0, decided: 6, precision: 4 / 6, recall: 1, f1: 0.8,
    timed_hits: 4, lead_s: 2.5, lead_p25_s: -1.25, lead_p75_s: 6.25,
    decided_normals: 2, decided_faults: 4, false_positive_rate: 1, false_negative_rate: 0,
    normal_label_union_s: 10800, fp_per_24h_normal_label: 16,
  };
  const ai = {
    ...rule, tp: 3, fp: 1, tn: 1, fn: 1, precision: 0.75, recall: 0.75, f1: 0.75,
    timed_hits: 3, lead_s: 0, lead_p25_s: null, lead_p75_s: null,
    false_positive_rate: 0.5, false_negative_rate: 0.25, fp_per_24h_normal_label: 8,
  };
  const base = { revision: 1, component: "joint_motor.front_left_hip", started: 10,
    ended: 7200, fault_at: null, note: "", status: "decided", candidates: 2, rule: true };
  const close = display({ total: 6, paired: 6, rule, paired_rule: rule, paired_ai: ai, items: [
    { ...base, label_id: "a", kind: "normal", ai: true, rule_outcome: "fp", ai_outcome: "fp" },
    { ...base, label_id: "b", kind: "fault", started: 7200, ended: 7300, ai: false,
      rule_outcome: "tp", ai_outcome: "fn" },
  ] });
  const table = await screen.findByRole("table", { name: "误报与漏检" });
  expect(values(table, /规则 · 有遥测/)).toEqual(["2", "2", "100.0%", "4", "0", "0.0%", "3.00 小时", "16"]);
  expect(values(table, /AI · 共同样本/)).toEqual(["2", "1", "50.0%", "4", "1", "25.0%", "3.00 小时", "8"]);
  expect(screen.getByText(/标注时长不能代表实际在线时长/)).toBeInTheDocument();
  expect(screen.getByText(/规则 触发（误报） · AI 确认故障（误报）/)).toBeInTheDocument();
  expect(screen.getByText(/AI 排除故障（漏检）/)).toBeInTheDocument();
  expect(screen.getAllByText(/P25–P75 为 -1.25 至 6.25 秒/)).toHaveLength(2);
  close();
});

it("distinguishes zero errors from missing denominators", async () => {
  const rule = { ...noData, decided: 1, decided_normals: 1, tn: 1, false_positive_rate: 0,
    normal_label_union_s: 86400, fp_per_24h_normal_label: 0 };
  const close = display({ total: 1, rule, paired_rule: noData, paired_ai: noData });
  const table = await screen.findByRole("table", { name: "误报与漏检" });
  expect(values(table, /规则 · 有遥测/)).toEqual(["1", "0", "0.0%", "0", "0", "—", "24.00 小时", "0"]);
  expect(values(table, /AI · 共同样本/)).toEqual(["0", "0", "—", "0", "0", "—", "—", "—"]);
  expect(screen.queryByText(/P25–P75/)).toBeNull();
  close();
});

it("keeps the original score table for legacy responses", async () => {
  const close = display({ rule: empty, paired_rule: empty, paired_ai: empty });
  expect(await screen.findByRole("table", { name: "检测表现与提前量" })).toBeInTheDocument();
  expect(screen.getByRole("columnheader", { name: "漏报" })).toBeInTheDocument();
  expect(screen.queryByRole("table", { name: "误报与漏检" })).toBeNull();
  expect(screen.getByText(/单次已记录费用均值 —/)).toBeInTheDocument();
  close();
});
