import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { FleetOperations } from "@/components/FleetOperations";
import { get } from "@/lib/fleet";

vi.mock("@/lib/fleet", async (load) => ({
  ...(await load<typeof import("@/lib/fleet")>()), get: vi.fn(),
}));

it("shows image drift only for reporting online nodes", async () => {
  const node = {
    heartbeat: 1700000000, active: 0, urgent: 0, unacknowledged: 0,
    online: true, backlog: 0, backlog_bytes: 0, quarantined: 0, oldest_age_s: null,
    used_bytes: 0, limit_bytes: 0, alerts: [], collector_version: "1.2.3",
  };
  vi.mocked(get).mockResolvedValue({
    tenant: "local", at: 1700000000, nodes: [
      { ...node, id: "one", collector_image: "dd:r1",
        mirror: { state: "failed", last_success: 1699999990, bytes: 4096, failures: 2 },
        handoff: { from: "archive-a", state: "copying", copied: 32, skipped: 2 } },
      { ...node, id: "two", collector_image: "dd:r2" },
      { ...node, id: "old", online: false, collector_image: "dd:r0" },
      { ...node, id: "unreported" },
    ],
  });
  const client = new QueryClient();
  const ui = render(<QueryClientProvider client={client}><FleetOperations /></QueryClientProvider>);
  expect(await screen.findByText(/在线节点存在 2 个镜像版本/)).toBeInTheDocument();
  expect(screen.getByText(/dd:r2/)).toBeInTheDocument();
  expect(screen.getByText(/未上报镜像/)).toBeInTheDocument();
  expect(screen.getByText(/archive-a.*已复制 32.*跳过 2/)).toBeInTheDocument();
  expect(screen.getByText(/队列备份.*失败.*4.0 KiB.*累计失败 2 次/)).toBeInTheDocument();
  ui.unmount();
  client.clear();
});
