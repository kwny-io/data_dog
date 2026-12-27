import { transferableAbortController } from "node:util";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import NotificationsPage from "@/app/notifications/page";
import { server } from "./msw/server";

vi.mock("@/lib/providers", () => ({ useTenant: () => ({ tenant: "drill" }) }));

const root = "http://localhost:3000/api/dd/v1";
const secret = "https://example.invalid/hook?key=secret-test";
const current = {
  rota_id: "rota-1", assignee: "夜班组", domain: "*", channel: "im", level: 2,
  start_at: 1000, end_at: 2000, target: secret,
};
const pending = {
  delivery_id: "d1", event_id: "evt-1", status: "pending", assignee: "值班甲", level: 1,
  channel: "im", attempts: 2, sent_at: 1010, ack_deadline: 1020, acked_at: null,
  has_error: true, target: secret, last_error: "raw-failure", receipt: "raw-receipt",
};
const failed = {
  delivery_id: "d2", event_id: "evt-2", status: "failed", assignee: "operator@example.invalid", level: 3,
  channel: "email", attempts: 1, sent_at: 1009,
};

let client: QueryClient;
function open() {
  client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(<QueryClientProvider client={client}><NotificationsPage /></QueryClientProvider>);
  return userEvent.setup();
}
// MSW constructs Node Request objects. Node 24 rejects jsdom's AbortSignal.
// Keep cancellation live while exercising the real client and request handlers.
beforeEach(() => {
  vi.stubGlobal("AbortController", function NativeController() {
    return transferableAbortController();
  });
});
afterEach(() => {
  client?.clear();
  vi.unstubAllGlobals();
});

function reads(items: object[], resolved: typeof current | null = current) {
  server.use(
    http.get(root + "/oncall", () => HttpResponse.json({
      items: resolved ? [resolved] : [], resolved,
    })),
    http.get(root + "/notifications", () => HttpResponse.json({ items, count: items.length })),
  );
}

function hold() {
  let release!: () => void;
  const wait = new Promise<void>(resolve => { release = resolve; });
  return { wait, release };
}

it("uses the server's shift, retains legacy rows and filters on the server without exposing raw fields", async () => {
  const requests: URLSearchParams[] = [];
  let suppliedTime = false;
  server.use(
    http.get(root + "/oncall", ({ request }) => {
      suppliedTime = new URL(request.url).searchParams.has("at");
      return HttpResponse.json({
        items: [{ ...current, rota_id: "other", assignee: "非当班组" }, current], resolved: current,
        delivery_enabled: false, default_im_configured: false, max_level: 2,
      });
    }),
    http.get(root + "/notifications", ({ request }) => {
      const params = new URL(request.url).searchParams;
      requests.push(params);
      const items = [pending, failed].filter(row =>
        (!params.has("status") || row.status === params.get("status")) &&
        (!params.has("event_id") || row.event_id === params.get("event_id")));
      return HttpResponse.json({ items, count: items.length });
    }),
  );
  const user = open();
  expect(await screen.findByText("夜班组")).toBeVisible();
  expect(screen.getByText(/外部通知已关闭/)).toBeVisible();
  expect(suppliedTime).toBe(false);
  expect(await screen.findByText("有异常记录")).toBeVisible();
  expect(screen.getByText("evt-2")).toBeVisible();
  expect(requests[0]?.toString()).toBe("newest=true&limit=50");
  expect(screen.getAllByRole("row")[1]).toHaveTextContent("evt-1");
  expect(document.body.textContent).not.toMatch(/example.invalid|secret-test|raw-failure|raw-receipt/);
  expect(JSON.stringify(client.getQueriesData({}))).not.toMatch(/example.invalid|secret-test|raw-failure|raw-receipt/);
  await user.selectOptions(screen.getByLabelText("投递状态"), "failed");
  expect(await screen.findByText("evt-2")).toBeVisible();
  expect(screen.queryByText("evt-1")).toBeNull();
  expect(requests.at(-1)?.get("status")).toBe("failed");
  await user.type(screen.getByLabelText("告警事件 ID"), "evt-1");
  await user.click(screen.getByRole("button", { name: "查询" }));
  expect(await screen.findByText("没有符合筛选条件的投递记录")).toBeVisible();
  expect(requests.at(-1)?.get("event_id")).toBe("evt-1");
  await user.click(screen.getByRole("button", { name: "清空筛选" }));
  expect(await screen.findByText("evt-1")).toBeVisible();
});

it("requires explicit acceptance, allows cancellation and blocks duplicate ACKs", async () => {
  const gate = hold();
  const bodies: string[] = [];
  const rows: object[] = [pending];
  reads(rows);
  server.use(http.post(root + "/alerts/evt-1/ack", async ({ request }) => {
    bodies.push(await request.text());
    await gate.wait;
    rows[0] = { ...pending, status: "acked", acked_at: 1015 };
    return HttpResponse.json({ acked: 1 });
  }));
  const user = open();
  const start = await screen.findByRole("button", { name: "确认接收" });
  await user.click(start);
  await user.click(screen.getByRole("button", { name: "取消" }));
  expect(bodies).toEqual([]);
  await user.click(start);
  expect(screen.getByText(/全部待确认通知将停止升级/)).toBeVisible();
  const confirm = screen.getByRole("button", { name: "确认接手并停止升级" });
  await user.dblClick(confirm);
  await waitFor(() => expect(bodies).toEqual([""]));
  expect(confirm).toBeDisabled();
  gate.release();
  expect(await screen.findByText(/已确认接收 1 条通知/)).toBeVisible();
  expect(screen.queryByRole("button", { name: "确认接收" })).toBeNull();
  expect(bodies).toHaveLength(1);
});

it("reports a zero-count ACK without claiming that a notification was received", async () => {
  reads([pending]);
  server.use(http.post(root + "/alerts/evt-1/ack", () => HttpResponse.json({ acked: 0 })));
  const user = open();
  await user.click(await screen.findByRole("button", { name: "确认接收" }));
  await user.click(screen.getByRole("button", { name: "确认接手并停止升级" }));
  expect(await screen.findByText("该告警已无待确认通知。")).toBeVisible();
});

it("requires a new confirmation after a rejected ACK and never renders its details", async () => {
  reads([pending]);
  let attempts = 0;
  server.use(http.post(root + "/alerts/evt-1/ack", () => {
    attempts++;
    return HttpResponse.json({ ok: false, error: "denied", detail: secret }, { status: 403 });
  }));
  const user = open();
  await user.click(await screen.findByRole("button", { name: "确认接收" }));
  await user.click(screen.getByRole("button", { name: "确认接手并停止升级" }));
  expect(await screen.findByText("没有访问权限")).toBeVisible();
  expect(document.body.textContent).not.toContain("secret-test");
  expect(screen.queryByRole("button", { name: "确认接手并停止升级" })).toBeNull();
  expect(attempts).toBe(1);
});

it("validates a local shift and sends exactly one controlled IM schedule without a destination", async () => {
  const gate = hold();
  const saved: unknown[] = [];
  reads([], null);
  server.use(http.put(root + "/oncall", async ({ request }) => {
    saved.push(await request.json());
    await gate.wait;
    return HttpResponse.json({ ok: true });
  }));
  const user = open();
  expect(await screen.findByText("当前时段无人值班")).toBeVisible();
  expect(await screen.findByText("暂无投递记录")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "安排值班" }));
  expect(screen.getByText("暂无排班")).toBeVisible();
  expect(screen.queryByLabelText(/地址|密钥|target/i)).toBeNull();
  await user.type(screen.getByLabelText("值班人或班组"), "  二班  ");
  await user.selectOptions(screen.getByLabelText("值班级别"), "2");
  const start = "2030-04-02T10:00";
  const end = "2030-04-02T18:00";
  fireEvent.change(screen.getByLabelText("开始时间"), { target: { value: start } });
  fireEvent.change(screen.getByLabelText("结束时间"), { target: { value: start } });
  const save = screen.getByRole("button", { name: "保存排班" });
  expect(save).toBeDisabled();
  expect(screen.getByText("结束时间必须晚于开始时间。")).toBeVisible();
  fireEvent.change(screen.getByLabelText("结束时间"), { target: { value: end } });
  await user.dblClick(save);
  await waitFor(() => expect(saved).toHaveLength(1));
  expect(save).toBeDisabled();
  expect(saved[0]).toEqual({
    domain: "*", level: 2, channel: "im", assignee: "二班",
    start_at: Date.parse(start) / 1000, end_at: Date.parse(end) / 1000,
  });
  gate.release();
  expect(await screen.findByText("已保存排班。")).toBeVisible();
  expect(saved).toHaveLength(1);
});

it("keeps tenant denial and empty data distinct and omits technical details", async () => {
  reads([], null);
  server.use(http.get(root + "/notifications", () =>
    HttpResponse.json({ detail: secret }, { status: 403 })));
  open();
  const error = await screen.findByRole("alert");
  expect(within(error).getByText("没有访问权限")).toBeVisible();
  expect(screen.queryByText("暂无投递记录")).toBeNull();
  expect(document.body.textContent).not.toContain("secret-test");
});
