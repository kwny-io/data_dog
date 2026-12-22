import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { Prognostics } from "@/components/Prognostics";
import { get, type Device } from "@/lib/fleet";

vi.mock("@/lib/fleet", async (load) => ({
  ...(await load<typeof import("@/lib/fleet")>()), get: vi.fn(),
}));

it("allows retrospective evaluation without an active cycle and shows signed error", async () => {
  const device = { id: "fleet.simulation.A", source: "simulation", revision: 1 } as Device;
  const mock = vi.mocked(get);
  const data = {
    total: 1, scored: 1, mae_h: 4, rmse_h: 4, bias_h: -4, limited: false,
    items: [{ cycle_id: "old", status: "scored", cutoff: 1700000000, component: "joint_motor.front_left_hip",
      age_h: 10, eligible: 6, eligible_failures: 4, actual_h: 30, predicted_h: 26 }],
  };
  mock.mockImplementation(async path => path.endsWith("/backtest") ? data : { components: [], result: null });
  const client = new QueryClient();
  const ui = render(<QueryClientProvider client={client}><Prognostics device={device} /></QueryClientProvider>);
  fireEvent.click(screen.getByText(/预测维护 · 工况基线/));
  const button = await screen.findByRole("button", { name: "回测本机失效周期" });
  expect(mock.mock.calls.some(([path]) => path.endsWith("/backtest"))).toBe(false);
  fireEvent.click(button);
  expect(await screen.findByText(/已评分 1 \/ 1/)).toBeInTheDocument();
  expect(screen.getByText(/平均偏差 -4 h/)).toBeInTheDocument();
  expect(screen.getByText(/预测 26 h.*实际 30 h/)).toBeInTheDocument();
  mock.mockResolvedValue({ ...data, scored: 0, mae_h: null, bias_h: null, rmse_h: null,
    items: [{ ...data.items[0], status: "insufficient", predicted_h: null }] });
  fireEvent.click(button);
  expect(await screen.findByText(/暂无可评分的失效周期/)).toBeInTheDocument();
  expect(screen.queryByText(/平均偏差/)).not.toBeInTheDocument();
  ui.unmount();
  client.clear();
});
