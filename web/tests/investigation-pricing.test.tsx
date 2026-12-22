import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { RunPanel } from "@/components/OperationsBoard";
import type { InvestigationRun } from "@/lib/api/types";

const row: InvestigationRun = {
  run_id: "one", candidate_id: "case-A", model: "alpha", status: "succeeded",
  created_at: new Date(2026, 9, 6, 12).getTime() / 1000, duration_ms: 1000,
  usage: { prompt_tokens: 1000, completion_tokens: 500, total_tokens: 1500,
    cost_estimated: false, cost_usd: 0.012 },
};
const other: InvestigationRun = {
  ...row, run_id: "two", candidate_id: "case-B", model: "beta",
  usage: { ...row.usage, cost_estimated: true, cost_usd: 0 },
};
const runs = [row, other];

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
});

it("keeps model-specific rates local, separate from log values, scoped to the current tenant", async () => {
  const user = userEvent.setup();
  const panel = render(<RunPanel rows={runs} tenant="tenant-A" />);
  await user.click(screen.getByText(/按模型单价/));
  const pick = screen.getByLabelText("计价模型");
  const save = screen.getByRole("button", { name: "保存单价" });
  await user.type(screen.getByLabelText("输入单价"), "2");
  expect(save).toBeDisabled();
  await user.type(screen.getByLabelText("输出单价"), "4");
  await user.click(save);
  const a = screen.getByRole("row", { name: /case-A/ });
  const b = screen.getByRole("row", { name: /case-B/ });
  expect(within(a).getByText("$0.012000")).toBeInTheDocument();
  expect(within(a).getByText("$0.004000")).toBeInTheDocument();
  expect(within(b).queryByText("$0.004000")).not.toBeInTheDocument();
  await user.selectOptions(pick, "beta");
  expect(screen.getByLabelText("输入单价")).toHaveValue(null);
  await user.type(screen.getByLabelText("输入单价"), "0");
  await user.type(screen.getByLabelText("输出单价"), "0");
  await user.click(save);
  expect(within(b).getByText("$0.000000")).toBeInTheDocument();
  panel.rerender(<RunPanel rows={runs} tenant="tenant-B" />);
  expect(screen.queryByText("$0.004000")).not.toBeInTheDocument();
  panel.rerender(<RunPanel rows={runs} tenant="tenant-A" />);
  expect(screen.getByLabelText("输入单价")).toHaveValue(2);
  expect(within(screen.getByRole("row", { name: /case-B/ })).getByText("$0.000000")).toBeInTheDocument();
  await user.click(screen.getByText(/按模型单价/));
  await user.click(screen.getByText("清空"));
  panel.unmount();
  render(<RunPanel rows={runs} tenant="tenant-A" />);
  expect(screen.getByLabelText("输入单价")).toHaveValue(null);
  expect(within(screen.getByRole("row", { name: /case-B/ })).getByText("$0.000000")).toBeInTheDocument();
});

it("groups successful runs by local day or model, counts missing costs separately", async () => {
  const user = userEvent.setup();
  render(<RunPanel rows={[
    ...runs, { ...row, run_id: "failed", status: "failed" },
    { ...row, run_id: "missing", created_at: row.created_at + 86400, duration_ms: 0, usage: {} },
  ]} tenant="local" />);
  const table = screen.getByRole("table", { name: "成功调查汇总" });
  const alpha = within(table).getByRole("row", { name: /alpha/ });
  expect(alpha).toHaveTextContent("1 / 2");
  expect(alpha).toHaveTextContent("$0.012000");
  expect(within(table).getByRole("row", { name: /beta/ })).not.toHaveTextContent("$0.000000");
  await user.selectOptions(screen.getByLabelText("汇总维度"), "day");
  expect(within(table).getByRole("row", { name: /2026-10-06/ })).toHaveTextContent("1 / 2");
  const empty = within(table).getByRole("row", { name: /2026-10-07/ });
  expect(empty).toHaveTextContent("0 / 1");
  expect(empty).not.toHaveTextContent("$");
});

it("keeps the optional demonstration separate even with no actual rows", async () => {
  const user = userEvent.setup();
  const ui = render(<RunPanel rows={[]} tenant="local" />);
  await user.click(screen.getByText("独立仿真试算"));
  expect(screen.getByText(/暂无调查日志/)).toBeInTheDocument();
  expect(screen.getByText(/样例单次费用.*\$0.006000/)).toBeInTheDocument();
  await user.clear(screen.getByLabelText("样例输入单价"));
  expect(screen.getByText(/样例单次费用.*—/)).toBeInTheDocument();
  expect(localStorage.length).toBe(0);
  ui.rerender(<RunPanel rows={[other]} tenant="local" />);
  expect(screen.queryByText("$0.006000")).not.toBeInTheDocument();
  expect(screen.getByLabelText("输入单价")).toHaveValue(null);
});

it("retains temporary pricing when browser storage is blocked", async () => {
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw Error("blocked"); });
  const user = userEvent.setup();
  render(<RunPanel rows={runs} tenant="A" />);
  await user.click(screen.getByText(/按模型单价/));
  await user.type(screen.getByLabelText("输入单价"), "2");
  await user.type(screen.getByLabelText("输出单价"), "4");
  await user.click(screen.getByRole("button", { name: "保存单价" }));
  expect(screen.getByText(/未能写入浏览器/)).toBeInTheDocument();
  expect(screen.getAllByText("$0.004000").length).toBeGreaterThan(0);
});
