import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it } from "vitest";
import { ForecastPanel, RunPanel } from "@/components/OperationsBoard";
import { DeviceCheck, inspectLog } from "@/components/DeviceCheck";
import { runCost, runStats } from "@/lib/run-stats";
import type { InvestigationRun } from "@/lib/api/types";

const row: InvestigationRun = {
  run_id: "inv_1",
  candidate_id: "cand_1",
  status: "succeeded",
  model: "",
  created_at: 1795063977,
  duration_ms: 3000,
  usage: {
    prompt_tokens: 2000,
    completion_tokens: 500,
    total_tokens: 2500,
    cost_usd: 0,
    cost_estimated: true,
  },
};

it("excludes missing prices, failed attempts and missing durations", () => {
  const stats = runStats(
    [
      row,
      { ...row, duration_ms: 5000 },
      { ...row, duration_ms: 0, usage: {} },
      { ...row, status: "failed" },
    ],
    "",
    "",
  );
  expect(stats).toMatchObject({
    median: 4000,
    p95: 5000,
    count: 3,
    priced: 0,
    meanCost: null,
    metered: 2,
  });
  expect(runCost(row, "2", "")).toBeNull();
  expect(runCost(row, "2", "-1")).toBeNull();
  expect(
    runCost({ ...row, usage: { ...row.usage, cost_estimated: false } }, "", ""),
  ).toBe(0);
  expect(runCost({ ...row, usage: {} }, "2", "4")).toBeNull();
});

it("prices only when both rates are provided, resets and paginates", async () => {
  const user = userEvent.setup();
  render(
    <RunPanel
      rows={Array.from({ length: 6 }, (_, i) => ({
        ...row,
        run_id: String(i),
        candidate_id: "demo" + i,
      }))}
    />,
  );
  await user.click(screen.getByText(/按模型单价/));
  await user.type(screen.getByLabelText("输入单价"), "2");
  await user.type(screen.getByLabelText("输出单价"), "4");
  expect(screen.getAllByText("$0.006000")).toHaveLength(6);
  await user.click(screen.getByText("下一页"));
  expect(screen.getByText("demo5")).toBeInTheDocument();
  await user.click(screen.getByText("清空"));
  expect(screen.queryByText("$0.006000")).toBeNull();
});

it("shows simulation ETA from the sample", () => {
  render(
    <ForecastPanel
      data={{
        rows: 8,
        points: 120,
        horizon_hours: 24,
        min_samples: 6,
        items: [
          {
            status: "warning",
            device_sn: "sim",
            component_ref: "hip",
            signal: "temperature",
            current: 80,
            threshold: 95,
            n_samples: 8,
            last_sample: 1795063977,
            eta_hours: 0.5,
            eta_lo_hours: 0.4,
            eta_hi_hours: 0.6,
          },
        ],
      }}
    />,
  );
  expect(screen.getByText(/预计 30.0 分钟/)).toBeInTheDocument();
});
it("checks an example locally and rejects broken device logs", async () => {
  const user = userEvent.setup();
  render(<DeviceCheck />);
  await user.click(screen.getByText("试用仿真样例"));
  expect(screen.getByRole("status")).toHaveTextContent("1 条样本格式通过");
  expect(() => inspectLog("null")).toThrow("event_id");
  expect(() => inspectLog("not-json")).toThrow("JSON");
});
