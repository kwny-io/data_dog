import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import Devices from "@/app/devices/page";
import { DeviceStudio } from "@/components/DeviceStudio";
import { parseLog } from "@/components/DeviceCheck";
import { exampleRun } from "@/lib/telemetry-replay";
import { request } from "@/lib/api/client";

vi.mock("@/lib/api/client", () => ({ request: vi.fn() }));

it("registers multiple simulated devices with collection disabled by default", async () => {
  const api = vi.mocked(request);
  api.mockResolvedValue({ items: [], total: 0 });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const user = userEvent.setup();
  const scroll = vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  try {
    render(
      <QueryClientProvider client={client}>
        <Devices />
      </QueryClientProvider>,
    );
    await user.type(screen.getByPlaceholderText("GO2-01, GO2-02"), "A，B");
    await user.click(screen.getByText("保存配置"));
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        "/v1/fleet/devices",
        expect.objectContaining({
          method: "POST",
          body: {
            devices: ["A", "B"].map((serial) =>
              expect.objectContaining({
                serial,
                enabled: false,
                source: "simulation",
                channel: "file",
              }),
            ),
          },
        }),
      ),
    );
  } finally {
    scroll.mockRestore();
    client.clear();
  }
});

it("uses stored angles and channel values without offering the simulation importer in history", async () => {
  const user = userEvent.setup();
  const rows = parseLog(
    exampleRun()
      .slice(0, 12)
      .map((r) => r.raw)
      .join("\n"),
  );
  expect(
    rows.every(
      (r) =>
        Number.isFinite(r.q) && Number.isFinite(r.current) && Number.isFinite(r.torque),
    ),
  ).toBe(true);
  render(
    <DeviceStudio archive={{ rows, label: "sample", temperature: 96, current: 8 }} />,
  );
  expect(screen.queryByText("内置仿真")).toBeNull();
  expect(screen.getByLabelText("回放时间")).toHaveValue("0");
  await user.selectOptions(screen.getByLabelText("关节指标"), "current");
  expect(screen.getByText(/3.00 A/)).toBeInTheDocument();
});
