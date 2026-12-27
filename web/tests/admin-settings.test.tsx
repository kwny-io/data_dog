import { fireEvent, render, screen } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { transferableAbortController } from "node:util";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { AdminSettings } from "@/components/AdminSettings";
import type { SettingsReport } from "@/lib/admin-settings";
import { server } from "./msw/server";

// Node 24's Request requires a native signal when MSW intercepts jsdom fetch.
beforeEach(() => {
  vi.stubGlobal("AbortController", function NativeController() {
    return transferableAbortController();
  });
});
afterEach(() => vi.unstubAllGlobals());

const url = "*/v1/admin/settings";
const defaults = {
  refresh_seconds: 15, investigate_timeout_s: 90, investigate_max_steps: 8, model: "",
};
const values = { ...defaults, model: "model-a", refresh_seconds: 30 };
const report: SettingsReport = {
  version: 2, values, defaults, effective: values, overridden: [], pending_restart: [],
  service: { api: "online", offline: true, asynchronous: true },
};

it("keeps suggested values local until saving and shows pending API restart", async () => {
  let body: unknown;
  server.use(
    http.get(url, () => HttpResponse.json(report)),
    http.put(url, async ({ request }) => {
      body = await request.json();
      return HttpResponse.json({ ...report, version: 3, values: defaults,
        effective: { ...defaults, model: "model-a" }, pending_restart: ["model"] });
    }),
  );
  render(<AdminSettings />);
  const refresh = await screen.findByLabelText("监控刷新间隔");
  const submit = screen.getByRole("button", { name: "保存设置" });
  expect(submit).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "增加监控刷新间隔" }));
  expect(refresh).toHaveValue(31);
  expect(submit).toBeEnabled();
  fireEvent.click(screen.getByRole("button", { name: "减少监控刷新间隔" }));
  expect(refresh).toHaveValue(30);
  expect(submit).toBeDisabled();
  fireEvent.change(refresh, { target: { value: "5" } });
  expect(screen.getByRole("button", { name: "减少监控刷新间隔" })).toBeDisabled();
  fireEvent.change(refresh, { target: { value: "121" } });
  expect(screen.getByRole("alert")).toHaveTextContent("5 至 120");
  expect(submit).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "恢复建议值" }));
  expect(refresh).toHaveValue(15);
  expect(screen.getByText("有未保存的修改")).toBeInTheDocument();
  expect(body).toBeUndefined();
  fireEvent.click(submit);
  await screen.findByText("设置已保存");
  expect(body).toEqual({ ...defaults, version: 2 });
  expect(screen.getByText(/1 项已保存的调查设置等待 API 重启/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "生效明细" }));
  expect(screen.getByRole("table")).toHaveTextContent("model-a");
});

it("shows deployment overrides and preserves edits on version conflict", async () => {
  server.use(
    http.get(url, () => HttpResponse.json({ ...report, overridden: ["model"],
      effective: { ...values, model: null } })),
    http.put(url, () => HttpResponse.json({ detail: "internal" }, { status: 409 })),
  );
  render(<AdminSettings />);
  expect(await screen.findByLabelText("默认调查模型")).toBeDisabled();
  const steps = screen.getByLabelText("调查最大步数");
  fireEvent.change(steps, { target: { value: "12" } });
  fireEvent.click(screen.getByRole("button", { name: "保存设置" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("其他管理员已更新设置");
  expect(screen.queryByText("internal")).toBeNull();
  expect(steps).toHaveValue(12);
  fireEvent.click(screen.getByRole("button", { name: "撤销修改" }));
  expect(steps).toHaveValue(8);
});

it("hides configuration when permission is denied", async () => {
  server.use(http.get(url, () => HttpResponse.json({}, { status: 403 })));
  render(<AdminSettings />);
  expect(await screen.findByRole("alert")).toHaveTextContent("仅本站管理员");
  expect(screen.queryByLabelText("默认调查模型")).toBeNull();
  expect(screen.getByRole("button", { name: "保存设置" })).toBeDisabled();
});
