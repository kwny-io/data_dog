import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { parseLog } from "@/components/DeviceCheck";
import { FaultScenario } from "@/components/FaultScenario";
import { createScenario, type ScenarioConfig } from "@/lib/fault-scenario";
import type { Device } from "@/lib/fleet";
import type { Sample } from "@/lib/telemetry-replay";

const device: Device = {
  serial: "DOG-007", id: "fleet.simulation.DOG-007", name: "", channel: "file",
  source: "simulation", topic: "", firmware: "3.3.2", enabled: false,
  temperature: 85, current: null, torque: null, revision: 2, last_seen: 0, owner: "",
};
const recipe: ScenarioConfig = {
  mode: "friction", condition: "sim_walk", part: "joint_motor.rear_left_knee",
  start: Date.UTC(2024, 3, 22), normalMinutes: 8, injectionMinutes: 2, seconds: 5,
  strength: 100, seed: 17,
};

it("round-trips every local frame through the file importer with repeatable IDs", () => {
  const run = createScenario(device, recipe);
  const rows = run.rows;
  expect(rows).toHaveLength(120);
  expect(JSON.parse(JSON.parse(rows[0]!.raw).payload_inline).axis_convention).toBe("standard");
  expect(JSON.parse(JSON.parse(rows[0]!.raw).payload_inline).simulation).toBe(true);
  expect(parseLog(rows.map(r => r.raw).join("\n"), Infinity)).toEqual(rows);
  expect(rows.every(r => r.device === device.serial && r.firmware === device.firmware &&
    r.part === recipe.part && r.id.length <= 80)).toBe(true);
  expect(rows.every(r => JSON.parse(JSON.parse(r.raw).payload_inline).operating_condition ===
    recipe.condition)).toBe(true);
  expect(new Set(rows.map(r => r.id)).size).toBe(rows.length);
  expect(createScenario(device, { ...recipe })).toEqual(run);
  expect(createScenario(device, { ...recipe, seed: 18 }).id).not.toBe(run.id);
  expect(createScenario(device, { ...recipe, strength: 75 }).id).not.toBe(run.id);
  expect(createScenario({ ...device, firmware: "3.2" }, recipe).id).not.toBe(run.id);
});

it("synchronizes the twelve joints and IMU, injecting only the selected joint", () => {
  const full = createScenario(device, { ...recipe, fullBody: true });
  const single = createScenario(device, recipe);
  expect(full.id).not.toBe(single.id);
  expect(full.rows).toHaveLength(1440);
  expect(parseLog(full.rows.map(r => r.raw).join("\n"), Infinity)).toEqual(full.rows);
  expect(new Set(full.rows.map(r => r.id)).size).toBe(1440);
  expect(full.rows.map(r => r.id).some(id => id.length > 80)).toBe(false);
  const last = full.rows.slice(-12);
  expect(new Set(last.map(r => r.part)).size).toBe(12);
  expect(new Set(last.map(r => [r.time, r.roll, r.pitch, r.yaw].join("/"))).size).toBe(1);
  expect(last.every(r => Number.isFinite(r.q) && Number.isFinite(r.roll))).toBe(true);
  expect(last.filter(r => r.value > 85).map(r => r.part)).toEqual([recipe.part]);
  expect(full.rows.filter(r => r.part === recipe.part).map(r => r.value))
    .toEqual(single.rows.map(r => r.value));
  expect(full.rows[12]?.q).not.toBe(full.rows[0]?.q);
  expect(createScenario(device, { ...recipe, fullBody: true }).rows.at(-1)).toEqual(last.at(-1));
  const stand = createScenario(device, { ...recipe, fullBody: true, condition: "sim_stand" });
  expect(stand.rows[0]?.q).toBe(stand.rows[12]?.q);
  expect(() => createScenario(device, { ...recipe, fullBody: true, normalMinutes: 90, seconds: 1 }))
    .toThrow(/12,000/);
});

it("defines contiguous half-open label windows independently of alert thresholds", () => {
  const run = createScenario(device, recipe);
  expect(run.injectionStart).toBe(recipe.start + 480000);
  expect(run.end).toBe(recipe.start + 600000);
  expect(run.rows.at(-1)?.time).toBe(run.end - 5000);
  expect(run.rows[96]?.time).toBe(run.injectionStart);
  expect(run.rows.slice(0, 96).every(r => Math.abs(r.value - 52) <= 0.36)).toBe(true);
  expect(run.faultAt).toBe(run.rows[112]?.time);
  expect(run.rows[112]?.value).toBeGreaterThan(99);
  expect(run.rows[112]?.current).toBeGreaterThan(19);
  expect(run.rows[112]?.torque).toBeGreaterThan(24);
  expect(createScenario({ ...device, temperature: 55 }, recipe)).toEqual(run);
  const control = createScenario(device, { ...recipe, mode: "normal" });
  expect(control.faultAt).toBeNull();
  expect(control.end).toBe(run.injectionStart);
  expect(control.rows.map(r => r.value)).toEqual(run.rows.slice(0, 96).map(r => r.value));
});

it("separates thermal, sustained load and intermittent current signatures", () => {
  const heat = createScenario(device, { ...recipe, mode: "heat" });
  expect(heat.rows.at(-1)?.value).toBeGreaterThan(99);
  expect(heat.rows.at(-1)?.current).toBeLessThan(5);
  const stall = createScenario(device, { ...recipe, mode: "stall" });
  expect(stall.faultAt).toBe(stall.injectionStart);
  expect(stall.rows[96]?.torque).toBeGreaterThan(24);
  const pulse = createScenario(device, { ...recipe, mode: "pulse" });
  expect(pulse.rows[96]?.current).toBeGreaterThan(19);
  expect(pulse.rows[98]?.current).toBeLessThan(5);
  expect(pulse.rows[102]?.current).toBeGreaterThan(19);
});

it("refuses incompatible targets and out-of-range recipes", () => {
  expect(() => createScenario({ ...device, source: "live" }, recipe)).toThrow();
  expect(() => createScenario({ ...device, channel: "mqtt" }, recipe)).toThrow();
  expect(() => createScenario({ ...device, firmware: "4.0" }, recipe)).toThrow();
  for (const edit of [
    { start: Date.now() }, { normalMinutes: 0 }, { seconds: 0 }, { strength: NaN },
    { seed: 1.5 }, { part: "outside" }, { injectionMinutes: 61 },
  ]) expect(() => createScenario(device, { ...recipe, ...edit })).toThrow();
});

it("previews only on request and hides the generator on live devices", async () => {
  const user = userEvent.setup();
  const preview = vi.fn<(rows: Sample[]) => void>();
  const view = render(<FaultScenario device={device} preview={preview} />);
  await user.click(screen.getByText("配置仿真故障"));
  expect(preview).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "生成本地预览" }));
  expect(preview).toHaveBeenCalledTimes(1);
  expect(preview.mock.calls[0]?.[0][0]?.firmware).toBe(device.firmware);
  await user.click(screen.getByLabelText(/整机仿真/));
  await user.click(screen.getByRole("button", { name: "生成本地预览" }));
  expect(preview.mock.calls[1]?.[0]).toHaveLength(1440);
  expect(screen.getByText(/120 帧.*12 个关节/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "下载 JSONL" })).toBeEnabled();
  view.rerender(<FaultScenario device={{ ...device, source: "live" }} preview={preview} />);
  expect(screen.queryByText("配置仿真故障")).toBeNull();
});
