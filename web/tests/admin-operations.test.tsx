import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { AdminOperations } from "@/components/AdminOperations";
import { refreshSeconds, type OperationsSnapshot } from "@/lib/admin-operations";

const get = vi.hoisted(() => vi.fn<(path: string, opts: { signal: AbortSignal }) => Promise<unknown>>());
vi.mock("@/lib/api/client", () => ({ request: get }));

const path = "/v1/admin/operations";
const sample: OperationsSnapshot = {
  ok: true,
  at: 1700000000,
  status: "partial",
  alerts: [],
  cpu: { percent: null, pending: true, logical_cores: 8 },
  memory: { percent: 50, total_bytes: 2 ** 32, available_bytes: 2 ** 31 },
  disk: { percent: 75, total_bytes: 2 ** 36, available_bytes: 2 ** 34 },
  database: { available: true, engine: "sqlite", latency_ms: 2.5 },
  process: { pid: 1234, uptime_seconds: 66, cpu_seconds: 3, python_threads: 8, rss_bytes: 1024 },
  collectors: { online: 0, nodes: [], truncated: false, online_backlog: null },
};

function respond(data: OperationsSnapshot = sample, delay = 15) {
  get.mockImplementation(async (url) => url === path ? data : { refresh_seconds: delay });
}

beforeEach(() => {
  get.mockReset();
  respond();
});

afterEach(() => { vi.useRealTimers(); });

it("shows pending CPU and an empty site without inventing queue totals", async () => {
  render(<AdminOperations />);
  expect(await screen.findByText("采样中")).toBeInTheDocument();
  expect(screen.getByText("可用 2 GiB / 4 GiB")).toBeInTheDocument();
  expect(screen.getByText("PID 1234")).toBeInTheDocument();
  expect(screen.getByText("SQLite")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "查看队列" }));
  expect(screen.getByText("本站暂无采集节点")).toBeInTheDocument();
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
  expect(get.mock.calls.map(([url]) => url)).toEqual(["/v1/admin/session", path]);
  for (const [, options] of get.mock.calls) expect(Object.keys(options)).toEqual(["signal"]);
});

it("shows measured zeroes, missing values, stale node state and actionable alerts", async () => {
  respond({
    ...sample,
    status: "warning",
    alerts: [{ code: "queue", message: "采集器积压", level: "warning" }],
    collectors: {
      online: 1, truncated: false, online_backlog: 0,
      nodes: [
        { id: "nodeA", state: "online", heartbeat_age_seconds: 2, backlog: 0, oldest_age_seconds: null,
          quarantined: 3, used_bytes: 900, limit_bytes: 1000, issues: ["存在隔离记录"] },
        { id: "nodeB", state: "offline", heartbeat_age_seconds: 35, backlog: null, oldest_age_seconds: null,
          quarantined: null, used_bytes: null, limit_bytes: null, issues: [] },
      ],
    },
  });
  render(<AdminOperations />);
  expect(await screen.findByText("采集器积压")).toBeInTheDocument();
  expect(screen.getByText("0 条")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "采集与队列" }));
  const table = within(screen.getByRole("table"));
  expect(table.getByText("存在隔离记录")).toBeInTheDocument();
  expect(table.getByText("无积压")).toBeInTheDocument();
  expect(table.getByText("历史快照")).toBeInTheDocument();
  expect(table.getAllByText("未上报")).toHaveLength(3);
});

it("separates a failed database probe from a site with no nodes", async () => {
  respond({
    ...sample, status: "critical", collectors: null,
    database: { available: false, engine: "postgresql", latency_ms: null },
    alerts: [{ code: "database", message: "数据库不可达", level: "critical" }],
  });
  render(<AdminOperations />);
  expect(await screen.findByText("数据库不可达")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "采集与队列" }));
  expect(screen.getByText("采集数据不可用")).toBeInTheDocument();
  expect(screen.queryByText("本站暂无采集节点")).not.toBeInTheDocument();
});

it("uses the session interval and allows pausing, manual refresh and resuming", async () => {
  vi.useFakeTimers();
  respond(sample, 7);
  const reads = () => get.mock.calls.filter(([url]) => url === path).length;
  const advance = async (ms: number) => {
    await act(async () => { await vi.advanceTimersByTimeAsync(ms); });
  };
  const { unmount } = render(<AdminOperations />);
  await advance(0);
  expect(screen.getByText(/每 7 秒刷新/)).toBeInTheDocument();
  await advance(6999);
  expect(reads()).toBe(1);
  await advance(1);
  expect(reads()).toBe(2);
  fireEvent.click(screen.getByRole("button", { name: "暂停自动刷新" }));
  await advance(21000);
  expect(reads()).toBe(2);
  fireEvent.click(screen.getByRole("button", { name: "立即刷新" }));
  await advance(0);
  expect(reads()).toBe(3);
  fireEvent.click(screen.getByRole("button", { name: "启用自动刷新" }));
  await advance(7000);
  expect(reads()).toBe(4);
  unmount();
  await advance(14000);
  expect(reads()).toBe(4);
});

it("marks the previous snapshot stale on network failure and clears it on access denial", async () => {
  render(<AdminOperations />);
  await screen.findByText("PID 1234");
  let status = 503;
  get.mockImplementation(async (url) => {
    if (url === path) throw { status, detail: "private-host" };
    return {};
  });
  fireEvent.click(screen.getByRole("button", { name: "立即刷新" }));
  expect(await screen.findByText("历史快照")).toBeInTheDocument();
  expect(screen.getByText("PID 1234")).toBeInTheDocument();
  status = 403;
  fireEvent.click(screen.getByRole("button", { name: "重试" }));
  expect(await screen.findByText("系统运维访问受限")).toBeInTheDocument();
  expect(screen.queryByText("PID 1234")).not.toBeInTheDocument();
  expect(screen.queryByText(/private-host/)).not.toBeInTheDocument();
});

it("defaults an invalid session refresh value to 15 seconds", () => {
  for (const raw of [null, undefined, "3", 0, -2, Infinity, NaN, 99999999]) {
    expect(refreshSeconds(raw)).toBe(15);
  }
});
