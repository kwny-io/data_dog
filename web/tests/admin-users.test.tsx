import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";

import LoginPage from "@/app/login/page";
import UsersPage from "@/app/users/page";
import { loginDestination, type Account, type AccountDirectory } from "@/lib/admin-users";
import { request } from "@/lib/api/client";

vi.mock("@/lib/api/client", () => ({ request: vi.fn() }));
const api = vi.mocked(request);
const base = "/v1/admin/users";
const secret = "synthetic-password";
const member: Account = {
  username: "repair",
  role: "technician",
  enabled: true,
  last_login_at: null,
  created_at: 1234,
  revision: 4,
  active_sessions: 1,
};
const directory: AccountDirectory = {
  actor: "root",
  users: [member, { ...member, username: "root", role: "admin" }],
  audit: [{ id: 1, at: 1234, actor: "root", action: "create", target: "repair", detail: "technician" }],
};

beforeEach(() => {
  api.mockReset();
  api.mockResolvedValue(directory);
});

it("only accepts a same-site page after login", () => {
  expect(loginDestination("/devices?filter=ok#list")).toBe("/devices?filter=ok#list");
  for (const next of [
    null, "https://elsewhere.invalid", "//elsewhere.invalid", "/\\elsewhere.invalid",
    "/a/..//elsewhere.invalid", "/%2f%2felsewhere.invalid", "/login?next=/login",
    "javascript:alert(1)", "/api/dd/v1/admin/users",
  ]) {
    expect(loginDestination(next)).toBe("/");
  }
});

it("sends credentials only in the login body, clears a failed password and hides raw errors", async () => {
  api.mockRejectedValueOnce({ status: 401, detail: secret });
  const user = userEvent.setup();
  render(<LoginPage />);
  await user.type(screen.getByLabelText("登录名"), "repair");
  const password = screen.getByLabelText("密码");
  await user.type(password, secret);
  await user.click(screen.getByRole("button", { name: "登录" }));
  expect(api).toHaveBeenCalledWith("/v1/admin/login", {
    method: "POST", body: { username: "repair", password: secret },
  });
  expect(await screen.findByRole("alert")).toHaveTextContent("账号或密码不正确");
  expect(password).toHaveValue("");
  expect(screen.queryByText(secret)).toBeNull();
});

it("filters members, displays the six roles and recent actions", async () => {
  const user = userEvent.setup();
  render(<UsersPage />);
  await screen.findByText("repair");
  await user.type(screen.getByRole("searchbox"), "维修");
  expect(screen.queryByText("root")).toBeNull();
  await user.selectOptions(screen.getByLabelText("筛选账号状态"), "disabled");
  expect(screen.getByText(/没有符合条件的账号/)).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "角色与职责" }));
  expect(screen.getAllByRole("row")).toHaveLength(7);
  await user.click(screen.getByRole("button", { name: "操作记录" }));
  const row = screen.getByRole("row", { name: /root.*新建账号.*repair/ });
  expect(row).toHaveTextContent("维修工程师");
});

it("requires matching passwords and creates a member without client identity fields", async () => {
  const user = userEvent.setup();
  render(<UsersPage />);
  await screen.findByText("repair");
  await user.click(screen.getByRole("button", { name: "新建账号" }));
  await user.type(screen.getByLabelText(/登录名/), "dispatch");
  await user.selectOptions(screen.getByRole("combobox", { name: "角色" }), "dispatcher");
  await user.type(screen.getByLabelText("新密码"), secret);
  await user.type(screen.getByLabelText("确认密码"), secret + "x");
  await user.click(screen.getByRole("button", { name: "确认新建账号" }));
  expect(screen.getByRole("alert")).toHaveTextContent("不一致");
  expect(api).toHaveBeenCalledTimes(1);
  await user.clear(screen.getByLabelText("确认密码"));
  await user.type(screen.getByLabelText("确认密码"), secret);
  await user.click(screen.getByRole("button", { name: "确认新建账号" }));
  await waitFor(() => expect(api).toHaveBeenCalledWith(base, {
    method: "POST", body: { username: "dispatch", role: "dispatcher", password: secret },
  }));
});

it("protects the last admin and sends revisions for account changes", async () => {
  const user = userEvent.setup();
  render(<UsersPage />);
  const root = await screen.findByRole("row", { name: /root/ });
  await user.click(within(root).getByRole("button", { name: "编辑" }));
  expect(screen.getByText(/这是最后一位/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "保存更改" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "取消" }));
  const repair = screen.getByRole("row", { name: /repair/ });
  await user.click(within(repair).getByRole("button", { name: "编辑" }));
  await user.selectOptions(screen.getByLabelText("账号状态"), "disabled");
  await user.click(screen.getByRole("button", { name: "保存更改" }));
  expect(api).toHaveBeenCalledWith(base + "/repair", {
    method: "PUT", body: { enabled: false, role: "technician", revision: 4 },
  });
});

it("requires confirmation before reset or session revocation", async () => {
  const user = userEvent.setup();
  render(<UsersPage />);
  const row = await screen.findByRole("row", { name: /repair/ });
  await user.click(within(row).getByRole("button", { name: "重置密码" }));
  expect(api).toHaveBeenCalledTimes(1);
  await user.type(screen.getByLabelText("新密码"), secret);
  await user.type(screen.getByLabelText("确认密码"), secret);
  await user.click(screen.getByRole("button", { name: "确认重置密码" }));
  expect(api).toHaveBeenCalledWith(base + "/repair/password", {
    method: "POST", body: { password: secret, revision: 4 },
  });
  const refreshed = await screen.findByRole("row", { name: /repair/ });
  await user.click(within(refreshed).getByRole("button", { name: "撤销会话" }));
  await user.click(screen.getByRole("button", { name: "确认撤销会话" }));
  expect(api).toHaveBeenCalledWith(base + "/repair/revoke", {
    method: "POST", body: { revision: 4 },
  });
});
