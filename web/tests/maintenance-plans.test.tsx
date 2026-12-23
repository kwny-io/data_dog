import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { MaintenancePlans } from "@/components/MaintenancePlans";
import { get, post } from "@/lib/fleet";
import { componentName } from "@/lib/vocabulary";

vi.mock("@/lib/fleet", async load => ({
  ...await load<typeof import("@/lib/fleet")>(), get: vi.fn(), post: vi.fn(),
}));

it("only creates a periodic ticket after review with the displayed version", async () => {
  const user = userEvent.setup();
  const plan = {device_id: "fleet.simulation.A", component: "joint_motor.front_left_hip",
    due: 1700000000, revision: 4, interval_days: 30, lead_days: 3, status: "overdue", enabled: true};
  vi.mocked(get).mockImplementation(async path => path.endsWith("/devices") ?
    { items: [] } : { source: "simulation", schedules: [plan], warnings: [] });
  vi.mocked(post).mockResolvedValue({order: {id: "ticket1"}});
  const client = new QueryClient();
  const view = render(<QueryClientProvider client={client}>
    <MaintenancePlans source="simulation" />
  </QueryClientProvider>);
  const action = await screen.findByRole("button", {name: "批准建单"});
  expect(action).toBeDisabled();
  expect(post).not.toHaveBeenCalled();
  await user.type(screen.getByPlaceholderText("审批依据"), "核对已到期");
  await user.click(action);
  await waitFor(() => expect(post).toHaveBeenCalledWith("/maintenance/approve", {
    device_id: plan.device_id, component: plan.component, revision: 4, due: plan.due, note: "核对已到期",
  }));
  view.unmount();
  client.clear();
});

it("labels simulated evidence with units and creates a whole-device reminder", async () => {
  const user = userEvent.setup();
  expect(componentName("whole_device")).toBe("整机");
  vi.mocked(post).mockClear();
  vi.mocked(get).mockImplementation(async path => path.endsWith("/devices") ?
    {items: [{id: "fleet.simulation.D0", serial: "D0"}]} : {
      source: "simulation", schedules: [], warning_count: 1, warnings: [{
        device_id: "fleet.simulation.D0", component: "joint_motor.front_left_hip",
        warning_id: "abc", peak_event: "event", signal: "temperature",
        peak: 105, limit: 95, replay: true, reason: "过热", started: 1700000000,
      }],
    });
  const client = new QueryClient();
  const view = render(<QueryClientProvider client={client}>
    <MaintenancePlans source="simulation" />
  </QueryClientProvider>);
  expect(await screen.findByText(/温度.*105.*95.*°C/)).toBeInTheDocument();
  await user.click(screen.getByRole("button", {name: "新增周期保养"}));
  await user.type(screen.getByPlaceholderText("fleet.simulation.…"), "fleet.simulation.D0");
  await user.click(screen.getByRole("button", {name: "保存周期"}));
  await waitFor(() => expect(post).toHaveBeenCalledWith("/maintenance/schedules", {
    device_id: "fleet.simulation.D0", component: "whole_device", due: expect.any(Number),
    interval_days: 30, lead_days: 3, revision: 0, enabled: true,
  }));
  view.unmount();
  client.clear();
});
