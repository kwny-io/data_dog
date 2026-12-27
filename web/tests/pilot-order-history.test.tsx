import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import MaintenancePage from "@/app/maintenance/page";
import { get } from "@/lib/fleet";

vi.mock("next/navigation", () => ({ useSearchParams: () => new URLSearchParams("order_id=ticket") }));
vi.mock("@/lib/fleet", async (load) => ({
  ...(await load<typeof import("@/lib/fleet")>()), get: vi.fn(),
}));

it("distinguishes the reviewer from the owner without attributing older entries", async () => {
  vi.mocked(get).mockImplementation(async (path) => path === "/orders" ? {
    total: 1, items: [{
      id: "ticket", title: "检查", revision: 3, state: "closed", owner: "bob", due: 100,
      device_id: "fleet.simulation.A", component: "motor",
      history: [
        { at: 10, action: "create", note: "旧记录", owner: "bob" },
        { at: 12, action: "repair", note: "已修", actor: "bob", owner: "bob" },
        { at: 14, action: "pass", note: "已核", actor: "cara", owner: "bob" },
      ],
    }],
  } : { total: 0, items: [] });
  const client = new QueryClient();
  const view = render(<QueryClientProvider client={client}><MaintenancePage /></QueryClientProvider>);
  await userEvent.setup().click(await screen.findByText(/处理记录/));
  expect(screen.getByText(/复检通过 · 操作人 cara · 负责人 bob · 已核/)).toBeVisible();
  expect(screen.getByText(/提交复检 · 操作人 bob · 已修/)).toBeVisible();
  expect(screen.getByText(/旧记录/)).not.toHaveTextContent("操作人");
  view.unmount();
  client.clear();
});
