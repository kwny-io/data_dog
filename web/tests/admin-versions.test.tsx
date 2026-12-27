import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { transferableAbortController } from "node:util";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import VersionsPage from "@/app/versions/page";
import type { VersionReport } from "@/lib/admin-versions";
import { server } from "./msw/server";

// Node 24's Request requires a native signal when MSW intercepts jsdom fetch.
beforeEach(() => {
  vi.stubGlobal("AbortController", function NativeController() {
    return transferableAbortController();
  });
});
afterEach(() => vi.unstubAllGlobals());

const data: VersionReport = {
  app_version: "1.1.0", api_version: "1.1.0",
  database: {
    engine: "sqlite", status: "pending", target: "head02", revision: "head01",
    auto_migrate: false, startup: "unrecorded",
  },
  release: {
    current: "1.2.0", previous: "1.0.0", staged: "1.3.0", status: "available",
    actions: [{ at: 1700000000, action: "activate", version: "1.2.0" }],
  },
  checks: [{ item: "migration", state: "blocked" }, { item: "backup", state: "review" }],
};
const path = "*/api/dd/v1/admin/versions";
function page() {
  render(<QueryClientProvider client={new QueryClient()}>
    <VersionsPage />
  </QueryClientProvider>);
  return userEvent.setup();
}

it("distinguishes running and selected versions and provides strictly local read-only plans", async () => {
  const calls: string[] = [];
  server.use(http.all(path, ({ request }) => {
    calls.push(request.method);
    return HttpResponse.json(data);
  }));
  const user = page();
  expect(await screen.findByText(/运行版本与已选版本不同/)).toBeVisible();
  expect(screen.getByText("待迁移")).toBeVisible();
  expect(screen.getByText("head02")).toBeVisible();
  expect(within(screen.getByRole("table")).getByText("选择新版本")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "升级前检查" }));
  expect(screen.getByRole("alert")).toHaveTextContent("请先处理阻塞项");
  expect(screen.getByText(/创建 SQLite 快照/)).toBeVisible();
  expect(screen.getByText(/目标为 1.3.0/)).toBeVisible();
  await user.click(screen.getByRole("button", { name: "回退计划" }));
  expect(screen.getByText(/目标为 1.0.0/)).toBeVisible();
  expect(screen.getByText(/不会回滚数据库/)).toBeVisible();
  expect(calls).toEqual(["GET"]);
});

it("does not claim a usable rollback when metadata is unavailable", async () => {
  server.use(http.get(path, () => HttpResponse.json({
    ...data, release: { status: "unavailable", current: null, previous: null, staged: null, actions: [] },
  })));
  const user = page();
  expect(await screen.findByText("无法核对发布记录")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "回退计划" }));
  expect(screen.getByText(/暂停回退/)).toBeVisible();
});

it("shows the permission error without server details", async () => {
  server.use(http.get(path, () => HttpResponse.json({ detail: "private-credential" }, { status: 403 })));
  page();
  expect(await screen.findByRole("alert")).toHaveTextContent("没有访问权限");
  expect(document.body.textContent).not.toContain("private-credential");
  expect(screen.queryByRole("table")).toBeNull();
});
