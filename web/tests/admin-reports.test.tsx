import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import AuditPage from "@/app/audit/page";
import ReportsPage from "@/app/reports/page";
import { request } from "@/lib/api/client";
import { reportCsv, type Report } from "@/lib/admin-reports";

vi.mock("@/lib/api/client", async load => ({
  ...(await load<typeof import("@/lib/api/client")>()), request: vi.fn(),
}));

const mock = vi.mocked(request);
const counts = { warnings: 3, urgent: 1, alerts: 2, critical: 1, orders_updated: 5, orders_closed: 2 };
const sample: Report = {
  period: "day", start: "2024-02-29", end: "2024-02-29", generated_at: "2024-02-29T13:00:00+08:00",
  totals: counts, days: [{ date: "2024-02-29", ...counts }],
  inventory: { total: 8, enabled: 6, live: 3, simulation: 5 },
};

function show(page: "audit" | "reports") {
  const client = new QueryClient();
  render(<QueryClientProvider client={client}>{page === "audit" ? <AuditPage /> : <ReportsPage />}</QueryClientProvider>);
}

afterEach(() => {
  mock.mockReset();
  vi.restoreAllMocks();
});

it("filters audit events by actor, action, date and result, restarting pagination", async () => {
  mock.mockImplementation(async (_path, options) => {
    const offset = Number(options?.query?.offset ?? 0);
    return {
      items: [{ actor: offset ? "second" : "lee", ts: Date.parse("2024-02-28T16:00:00Z") / 1000,
        action: "alert.ack", outcome: "allowed" }],
      total: 26, offset, limit: 25, has_more: !offset, counts: { allowed: 26 },
    };
  });
  show("audit");
  expect(await screen.findByText("2024-02-29 00:00:00")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "下一页" }));
  expect(await screen.findByText("second")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("操作人"), { target: { value: "lee" } });
  fireEvent.change(screen.getByLabelText("动作"), { target: { value: "alert.ack" } });
  fireEvent.change(screen.getByLabelText("开始日期"), { target: { value: "2024-02-29" } });
  fireEvent.click(screen.getByRole("button", { name: "查询" }));
  expect(await screen.findByText("lee")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "成功" }));
  await waitFor(() => expect(mock).toHaveBeenLastCalledWith("/v1/admin/audit",
    expect.objectContaining({ query: { actor: "lee", action: "alert.ack", outcome: "allowed",
      start: "2024-02-29", end: "", offset: 0, limit: 25 } })));
});

it("sends only calendar filters, handles empty ranges and blocks inverted date exports", async () => {
  mock.mockResolvedValue(sample);
  show("reports");
  expect(await screen.findByText("2024-02-29 至 2024-02-29")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("统计日期"), { target: { value: "2024-02-29" } });
  fireEvent.click(screen.getByRole("button", { name: "周报" }));
  await waitFor(() => expect(mock).toHaveBeenLastCalledWith("/v1/admin/reports",
    expect.objectContaining({ query: { period: "week", anchor: "2024-02-29" } })));
  mock.mockResolvedValue({ ...sample, totals: { ...counts, alerts: 0, orders_updated: 0, warnings: 0 }, days: [] });
  fireEvent.click(screen.getByRole("button", { name: "自定义区间" }));
  fireEvent.change(screen.getByLabelText("开始日期"), { target: { value: "2024-02-28" } });
  fireEvent.change(screen.getByLabelText("结束日期"), { target: { value: "2024-03-01" } });
  expect(await screen.findByText("区间内暂无业务记录")).toBeInTheDocument();
  expect(mock).toHaveBeenLastCalledWith("/v1/admin/reports",
    expect.objectContaining({ query: { period: "range", start: "2024-02-28", end: "2024-03-01" } }));
  fireEvent.change(screen.getByLabelText("开始日期"), { target: { value: "2024-03-02" } });
  expect(screen.getByRole("alert")).toHaveTextContent("开始日期不能晚于结束日期");
  expect(screen.getByRole("button", { name: "导出 CSV" })).toBeDisabled();
});

it("quotes fields, neutralizes formulas and exports only the intended columns", () => {
  const malicious = ['=1+1', ' +1', '\t-1', '\r@A1', '＝2', 'label,"a"'];
  const csv = reportCsv({ ...sample, days: malicious.map(date => ({ ...counts, date, secret: "HIDDEN" })) });
  expect(csv.startsWith("\uFEFF")).toBe(true);
  expect(csv).toContain('"汇总","2024-02-29 至 2024-02-29","3","1","2","1","5","2","8","6","3","5"');
  for (const field of ["=1+1", " +1", " -1", " @A1", "＝2"]) expect(csv).toContain("\"'" + field + '"');
  expect(csv).toContain('"label,""a"""');
  expect(csv).not.toContain("HIDDEN");
});

it("downloads the displayed report without fetching new data", async () => {
  mock.mockResolvedValue(sample);
  const create = vi.fn(() => "blob:report");
  const revoke = vi.fn();
  const previous = globalThis.URL;
  class LocalURL extends previous {
    static override createObjectURL = create;
    static override revokeObjectURL = revoke;
  }
  vi.stubGlobal("URL", LocalURL);
  let filename = "";
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
    filename = this.download;
  });
  try {
    show("reports");
    const button = screen.getByRole("button", { name: "导出 CSV" });
    await waitFor(() => expect(button).toBeEnabled());
    fireEvent.click(button);
    expect(mock).toHaveBeenCalledTimes(1);
    expect(create).toHaveBeenCalledWith(expect.any(Blob));
    expect(click).toHaveBeenCalledTimes(1);
    expect(filename).toBe("data-dog-2024-02-29_2024-02-29.csv");
  } finally {
    vi.unstubAllGlobals();
  }
});

it.each(["audit", "reports"] as const)("hides server exception details on %s", async page => {
  mock.mockRejectedValue(new Error("HIDDEN raw exception"));
  show(page);
  expect(await screen.findByRole("alert")).toHaveTextContent("读取失败");
  expect(screen.queryByText(/HIDDEN/)).toBeNull();
});
