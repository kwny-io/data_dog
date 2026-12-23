import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { RepairCases, SimilarRepairs } from "@/components/RepairCases";
import { request } from "@/lib/api/client";

vi.mock("@/lib/api/client", () => ({ request: vi.fn() }));

const entry = {
  id: "verified", device_id: "fleet.simulation.A", component: "joint_motor.front_left_hip",
  title: "关节温度报警", repair: "清理散热口", review: "复检正常", updated: 200,
  signals: ["temperature"], same_device: true, matched: ["temperature"],
};
const page = { source: "simulation", items: [entry], total: 1, truncated: false };

it("opens the selected library on demand and hides previous source results", async () => {
  const api = vi.mocked(request).mockReset().mockResolvedValue(page);
  const user = userEvent.setup();
  const client = new QueryClient();
  function library(source: "simulation" | "live") {
    return <QueryClientProvider client={client}><RepairCases source={source} /></QueryClientProvider>;
  }
  const view = render(library("simulation"));
  try {
    expect(api).not.toHaveBeenCalled();
    await user.click(screen.getByText(/维修知识库/));
    expect(await screen.findByText(/清理散热口/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /查看工单/ }).getAttribute("href")).toContain("order_id=verified");
    await user.type(screen.getByRole("searchbox"), "散热");
    await user.click(screen.getByRole("button", { name: "查询案例" }));
    expect(api).toHaveBeenLastCalledWith("/v1/fleet/repair-cases",
      { query: { source: "simulation", q: "散热", offset: 0, limit: 5 } });
    view.rerender(library("live"));
    expect(screen.queryByText(/清理散热口/)).toBeNull();
  } finally {
    view.unmount();
    client.clear();
  }
});

it("gets similar repairs by order id and shows matching reasons", async () => {
  const api = vi.mocked(request).mockReset().mockResolvedValue(page);
  const user = userEvent.setup();
  const client = new QueryClient();
  const view = render(<QueryClientProvider client={client}><SimilarRepairs orderId="ticket" /></QueryClientProvider>);
  try {
    expect(api).not.toHaveBeenCalled();
    await user.click(screen.getByText("相似维修案例"));
    expect(await screen.findByText(/同设备.*温度/)).toBeInTheDocument();
    expect(api).toHaveBeenCalledWith("/v1/fleet/orders/ticket/similar-repairs", { query: undefined });
    expect(screen.getByText(/复检正常/)).toBeInTheDocument();
  } finally {
    view.unmount();
    client.clear();
  }
});
