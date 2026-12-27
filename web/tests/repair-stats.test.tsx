import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { RepairStats } from "@/components/RepairStats";
import MaintenancePage from "@/app/maintenance/page";
import { get, post } from "@/lib/fleet";

vi.mock("next/navigation", () => ({ useSearchParams: () => new URLSearchParams() }));
vi.mock("@/lib/fleet", async load => ({
  ...(await load<typeof import("@/lib/fleet")>()), get: vi.fn(), post: vi.fn(),
}));

it("distinguishes zero recorded cost from missing reliability samples", async () => {
  vi.mocked(get).mockResolvedValue({ source: "simulation", closed: 2, priced: 1, failures: 1,
    total_fen: 0, timed: 0, intervals: 0, mttr_minutes: null, mtbf_hours: null });
  const client = new QueryClient();
  const view = render(<QueryClientProvider client={client}><RepairStats source="simulation" /></QueryClientProvider>);
  expect(await screen.findByText("¥0.00")).toBeInTheDocument();
  expect(screen.getAllByText("—")).toHaveLength(2);
  expect(get).toHaveBeenCalledWith("/maintenance/stats", { source: "simulation" });
  view.unmount();
  client.clear();
});

it("submits exact integer fen and distinguishes uptime from repair time", async () => {
  vi.mocked(get).mockImplementation(async path => path === "/orders" ? {
    total: 1, items: [{ id: "a1", revision: 2, state: "assigned", device_id: "fleet.simulation.A",
      component: "motor", title: "Check", due: 100, history: [] }],
  } : { total: 0, items: [], source: "simulation" });
  const client = new QueryClient();
  const user = userEvent.setup();
  const view = render(<QueryClientProvider client={client}><MaintenancePage /></QueryClientProvider>);
  const cost = await screen.findByLabelText("维修总费用（元）");
  await user.type(screen.getByPlaceholderText("维修措施与更换记录"), "repair");
  await user.type(cost, "1.005");
  expect(screen.getByRole("button", { name: "提交复检" })).toBeDisabled();
  await user.clear(cost);
  await user.type(cost, "16.29");
  await user.click(screen.getByRole("button", { name: "维护审批" }));
  expect(screen.queryByRole("button", { name: "提交复检" })).toBeNull();
  await user.click(screen.getByRole("button", { name: "全部工单" }));
  expect(screen.getByPlaceholderText("维修措施与更换记录")).toHaveValue("repair");
  expect(screen.getByLabelText("维修总费用（元）")).toHaveValue("16.29");
  await user.type(screen.getByLabelText("实际维修用时（分钟）"), "24");
  await user.type(screen.getByLabelText("距上次故障运行小时数"), "64.5");
  await user.click(screen.getByRole("button", { name: "提交复检" }));
  await waitFor(() => expect(post).toHaveBeenCalledWith("/orders/a1",
    expect.objectContaining({ repair_cost_fen: 1629, repair_minutes: 24, interval_hours: 64.5 })));
  view.unmount();
  client.clear();
});
