import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { FleetRisk } from "@/components/FleetRisk";
import { request } from "@/lib/api/client";

vi.mock("@/lib/api/client", () => ({ request: vi.fn() }));

it("keeps simulation risk and replay links separate from live status", async () => {
  const api = vi.mocked(request);
  api.mockResolvedValue({
    ok: true, source: "simulation", total: 1, truncated: false,
    items: [{
      device_id: "fleet.simulation.A", name: "Dog A", serial: "A", total: 3, urgent: 2,
      live: 0, live_urgent: 0, replay: 3, repeats: 2, repeated_groups: 1,
      clues: [{ component: "joint_motor.front_left_hip", signal: "temperature",
        start: 1780000000, warning_id: "w1", mode: "replay", peak: 92, limit: 80,
        repeats: 2, level: "urgent", count: 8, combined: true }],
    }],
  });
  const focus = vi.fn();
  const user = userEvent.setup();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(
    <QueryClientProvider client={client}>
      <FleetRisk source="simulation" focus={focus} />
    </QueryClientProvider>,
  );
  try {
    expect(await screen.findByText(/Dog A/)).toBeInTheDocument();
    expect(api).toHaveBeenCalledWith("/v1/fleet/monitor/risks", {
      query: { source: "simulation", days: 7, limit: 10, offset: 0 },
    });
    expect(screen.getByText(/恢复后再触发 2 次/)).toBeInTheDocument();
    expect(screen.getByText(/回放记录/)).toBeInTheDocument();
    const replay = screen.getByRole("link", { name: /回放前后/ }).getAttribute("href");
    expect(replay).toContain("/devices/fleet.simulation.A?");
    expect(replay).toContain("component=joint_motor.front_left_hip");
    expect(replay).toContain("at=1780000000");
    await user.click(screen.getByRole("button", { name: "筛选预警" }));
    expect(focus).toHaveBeenCalledWith("fleet.simulation.A");
    api.mockResolvedValue({ ok: true, source: "live", total: 0, items: [] });
    view.rerender(
      <QueryClientProvider client={client}>
        <FleetRisk source="live" focus={focus} />
      </QueryClientProvider>,
    );
    expect(await screen.findByText(/没有预警记录/)).toBeInTheDocument();
    expect(screen.queryByText(/Dog A/)).toBeNull();
  } finally {
    view.unmount();
    client.clear();
  }
});
