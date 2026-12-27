import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";

import { AdminData } from "@/components/AdminData";
import { request } from "@/lib/api/client";
import { dataRoot, type Overview } from "@/lib/admin-data";

vi.mock("@/lib/api/client", () => ({ request: vi.fn() }));
const api = vi.mocked(request);
const id = "a".repeat(32);
const overview: Overview = {
  engine: "sqlite", online: true, database_bytes: 8192, free_bytes: 1048576,
  reason: "", counts: { fleet_devices: 2, telemetry_events: 120 },
  items: [{
    id, created_at: 1750000000, verified_at: 1750000000,
    bytes: 4096, drilled_at: null, changed: false,
  }],
};

beforeEach(() => {
  api.mockReset();
  api.mockResolvedValue(overview);
});

it("creates an online snapshot and displays the actual backup size", async () => {
  api.mockResolvedValueOnce({ ...overview, items: [] })
    .mockResolvedValueOnce({ id, bytes: 4096, counts: overview.counts });
  render(<AdminData />);
  fireEvent.click(await screen.findByRole("button", { name: "立即备份" }));
  expect(await screen.findByText(/快照大小 4 KiB/)).toBeInTheDocument();
  expect(await screen.findByText(id)).toBeInTheDocument();
  expect(api).toHaveBeenCalledWith(dataRoot + "/backups", expect.objectContaining({ method: "POST" }));
  expect(screen.queryByText("下载")).not.toBeInTheDocument();
});

it("checks a registered backup then compares the drill counts to current data", async () => {
  render(<AdminData />);
  const check = await screen.findByRole("button", { name: "校验" });
  api.mockResolvedValueOnce({ id, verified: true, counts: overview.counts });
  fireEvent.click(check);
  await screen.findByText(/备份完整性校验通过/);
  expect(api).toHaveBeenCalledWith(dataRoot + "/backups/" + id + "/verify",
    expect.objectContaining({ method: "POST" }));
  const drill = screen.getByRole("button", { name: "恢复演练" });
  await waitFor(() => expect(drill).toBeEnabled());
  api.mockResolvedValueOnce({ id, drilled: true, counts: { fleet_devices: 1 } });
  fireEvent.click(drill);
  expect(await screen.findByText(/恢复演练通过/)).toBeInTheDocument();
  expect(screen.getByText("演练库 · aaaaaaaa")).toBeInTheDocument();
  expect(screen.getByRole("cell", { name: "1" })).toBeInTheDocument();
  expect(screen.getByRole("cell", { name: "2" })).toBeInTheDocument();
  expect(api).toHaveBeenCalledWith(dataRoot + "/backups/" + id + "/drill",
    expect.objectContaining({ method: "POST" }));
});

it("requires a new preview after edits, then submits only the preview id and confirmation", async () => {
  render(<AdminData />);
  fireEvent.click(await screen.findByRole("button", { name: "过期清理" }));
  const plan = {
    preview_id: "b".repeat(32), days: 30, ids: [id], bytes: 4096,
    protected_id: "c".repeat(32), skipped: 0, expires_at: 1800000000,
  };
  const preview = screen.getByRole("button", { name: "预览清理" });
  api.mockResolvedValueOnce(plan);
  fireEvent.click(preview);
  expect(await screen.findByRole("button", { name: "确认删除" })).toBeDisabled();
  fireEvent.change(screen.getByLabelText("保留天数"), { target: { value: "40" } });
  expect(screen.queryByRole("button", { name: "确认删除" })).not.toBeInTheDocument();
  api.mockResolvedValueOnce({ ...plan, days: 40 });
  fireEvent.click(preview);
  const confirm = await screen.findByRole("button", { name: "确认删除" });
  expect(api).toHaveBeenCalledWith(dataRoot + "/cleanup/preview",
    expect.objectContaining({ method: "POST", body: { days: 40 } }));
  fireEvent.change(screen.getByLabelText("输入「确认清理」"), { target: { value: "确认清理" } });
  expect(confirm).toBeEnabled();
  api.mockResolvedValueOnce({ removed: 1, bytes: 4096 });
  fireEvent.click(confirm);
  expect(await screen.findByText(/已清理 1 份过期备份/)).toBeInTheDocument();
  expect(api).toHaveBeenCalledWith(dataRoot + "/cleanup", expect.objectContaining({
    method: "POST", body: { preview_id: plan.preview_id, confirm: "确认清理" },
  }));
  expect(screen.queryByRole("button", { name: "确认删除" })).not.toBeInTheDocument();
});

it("shows operator commands without online write controls on PostgreSQL", async () => {
  api.mockResolvedValueOnce({ ...overview, engine: "postgresql", online: false, items: [] });
  render(<AdminData />);
  expect(await screen.findByText(/pilot_backup.py/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "立即备份" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "过期清理" })).not.toBeInTheDocument();
});

it("does not reflect error details to a denied user", async () => {
  api.mockRejectedValueOnce({ status: 403, detail: "hidden-database-password" });
  render(<AdminData />);
  expect(await screen.findByRole("alert")).toHaveTextContent("仅本站管理员");
  expect(screen.queryByText(/hidden-database/)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "立即备份" })).not.toBeInTheDocument();
});
