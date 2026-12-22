import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { ConnectionStatus, ConnectionWizard } from "@/components/ConnectionWizard";

afterEach(() => { vi.unstubAllGlobals(); });
const prepare = "一键准备仿真演练";
const write = "确认新建并写入 288 条仿真数据";

function mount(mode: "ok" | "existing" | "wrong" | "retry" | "changed" = "ok") {
  const user = userEvent.setup();
  const saved = vi.fn();
  const created: Record<string, unknown>[] = [];
  const batches: { device: string | null; events: { event_id: string; device_sn: string; component_hint: string }[] }[] = [];
  let id = "";
  function registered() {
    return { ...created[0], id, revision: 1, source: mode === "wrong" ? "live" : "simulation" };
  }
  vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
    const path = new URL(url, "http://localhost").pathname.split("/v1/fleet")[1];
    const body = JSON.parse(String(options.body || "{}"));
    if (path === "/setup/sources") return Response.json({ items: [] });
    if (path === "/setup/check") {
      const spec = body;
      id = "fleet.simulation." + spec.serial;
      return Response.json({ id, state: mode === "existing" ? "issue" : "configured",
        checks: mode === "existing" ? [{ level: "fail", title: "编号", message: "编号已登记" }] : [] });
    }
    if (path === "/devices" && options.method === "POST") {
      created.push(...body.devices);
      return Response.json({ items: [registered()] });
    }
    if (path === "/devices") return Response.json({
      items: [{ ...registered(), revision: mode === "changed" && batches.length >= 2 ? 2 : 1 }], total: 1,
    });
    if (path === "/collect") {
      const { events } = body;
      batches.push({ device: new Headers(options.headers).get("X-Device-Sn"), events });
      if ((mode === "retry" || mode === "changed") && batches.length === 2)
        return Response.json({ ok: false, error: "unavailable" }, { status: 503 });
      return Response.json({ accepted: events.length, duplicates: 0 });
    }
    if (path === "/devices/" + id + "/connection")
      return Response.json({ id, state: "imported", samples: [], checks: [], at: 1700000000 });
    throw Error("Unexpected request " + url);
  });
  function Page() {
    const [current, set] = useState("");
    return <>
      <ConnectionWizard onSaved={value => { set(value); saved(value); }} />
      {current && <ConnectionStatus id={current} close={() => set("")} />}
    </>;
  }
  render(<QueryClientProvider client={new QueryClient()}><Page /></QueryClientProvider>);
  return { user, created, batches, saved };
}

async function preview(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole("button", { name: prepare }));
  const submit = await screen.findByRole("button", { name: write });
  await waitFor(() => expect(submit).toBeEnabled());
  return submit;
}

it("keeps preparation read-only and writes the preview only after confirmation", async () => {
  const { user, created, batches, saved } = mount();
  const submit = await preview(user);
  expect(screen.getByText(/12 个关节/)).toBeInTheDocument();
  expect(created).toHaveLength(0);
  expect(batches).toHaveLength(0);
  await user.click(submit);
  await screen.findByText("已导入历史样本", {}, { timeout: 5000 });
  expect(created).toHaveLength(1);
  expect(created[0]).toMatchObject({ source: "simulation", channel: "file", enabled: true, revision: 0 });
  const key = "fleet.simulation." + created[0]?.serial;
  expect(saved).toHaveBeenCalledWith(key);
  expect(batches.map(b => b.events.length)).toEqual([96, 96, 96]);
  expect(batches.every(b => b.device === key)).toBe(true);
  const events = batches.flatMap(b => b.events);
  expect(new Set(events.map(e => e.component_hint)).size).toBe(12);
  expect(new Set(events.map(e => e.event_id)).size).toBe(288);
  expect(events.every(e => e.device_sn === created[0]?.serial)).toBe(true);
  expect(screen.getByText("设备详情与导入 →")).toHaveAttribute("href", "/devices/" + key);
}, 8000);

it("does not register a conflicting ID, and hides practice in live mode", async () => {
  const { user, created } = mount("existing");
  await user.click(screen.getByRole("button", { name: prepare }));
  await screen.findByText(/编号已登记/);
  expect(screen.getByRole("button", { name: write })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "返回接入向导" }));
  await user.selectOptions(screen.getByLabelText("数据来源"), "live");
  expect(screen.queryByRole("button", { name: prepare })).toBeNull();
  expect(created).toHaveLength(0);
});

it("refuses to send telemetry when the registered identity differs", async () => {
  const { user, batches, saved } = mount("wrong");
  await user.click(await preview(user));
  await screen.findByText(/设备身份或配置不匹配/);
  expect(batches).toHaveLength(0);
  expect(saved).not.toHaveBeenCalled();
});

it.each(["retry", "changed"] as const)("checks identity before resuming a partial write (%s)", async mode => {
  const { user, batches, created, saved } = mount(mode);
  await user.click(await preview(user));
  const retry = await screen.findByRole("button", { name: "继续写入剩余仿真数据" }, { timeout: 4000 });
  await user.click(retry);
  if (mode === "retry") {
    await waitFor(() => expect(saved).toHaveBeenCalledOnce(), { timeout: 4000 });
    expect(batches).toHaveLength(4);
    expect(batches[1]?.events).toEqual(batches[2]?.events);
  } else {
    await screen.findByText(/设备身份或配置不匹配/);
    expect(batches).toHaveLength(2);
    expect(saved).not.toHaveBeenCalled();
  }
  expect(created).toHaveLength(1);
}, 8000);
