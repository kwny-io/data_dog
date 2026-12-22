import type { Device } from "./fleet";
import { maxSamples, minute, type Sample } from "./telemetry-replay";

export const modes = {
  heat: "持续升温",
  stall: "电流与扭矩突升",
  friction: "温度、电流与扭矩共同上升",
  pulse: "间歇性过流",
  normal: "全程正常对照",
} as const;

export const conditions = {
  sim_stand: { name: "静止站立", temp: 42, amps: 1.8, torque: 2 },
  sim_walk: { name: "平地行走", temp: 52, amps: 4, torque: 4 },
  sim_load: { name: "负重行走", temp: 60, amps: 6, torque: 7 },
} as const;

export const joints = ["front_left", "front_right", "rear_left", "rear_right"].flatMap(
  leg => ["hip", "thigh", "knee"].map(axis => "joint_motor." + leg + "_" + axis),
);

export const periods = [1, 2, 5, 10, 15, 30];
export type ScenarioConfig = {
  fullBody?: boolean;
  mode: keyof typeof modes;
  condition: keyof typeof conditions;
  part: string;
  start: number; // Unix milliseconds
  normalMinutes: number;
  injectionMinutes: number;
  seconds: number;
  strength: number;
  seed: number;
};

function integer(n: number, min: number, max: number) {
  return Number.isInteger(n) && n >= min && n <= max;
}

// Encode the recipe in the event ID. The gateway also namespaces IDs by device.
function runId(device: Device, c: ScenarioConfig) {
  let tag = 5381;
  for (const char of device.serial + "/" + device.firmware)
    tag = (Math.imul(tag, 33) ^ char.charCodeAt(0)) >>> 0;
  const fields = [tag, c.start, joints.indexOf(c.part), Object.keys(modes).indexOf(c.mode),
    Object.keys(conditions).indexOf(c.condition), c.normalMinutes, c.injectionMinutes,
    c.seconds, c.strength, c.seed];
  return (c.fullBody ? "sim12v1-" : "sim1-") + fields.map(n => n.toString(36)).join("-");
}

// A sampled diagonal gait for replay. All twelve motors share one IMU frame.
function pose(phase: number, joint: number, moving: boolean) {
  const leg = Math.floor(joint / 3);
  const stride = moving ? 1 : 0;
  const angle = phase + (leg === 1 || leg === 2 ? Math.PI : 0);
  const side = leg % 2 ? -1 : 1;
  const q = [
    side * 0.05 + stride * 0.035 * Math.sin(angle),
    0.82 + stride * 0.21 * Math.cos(angle),
    -1.6 - stride * 0.29 * Math.max(0, Math.sin(angle)),
  ][joint % 3]!;
  const rad = (x: number) => +x.toFixed(5) || 0; // JSON normalizes negative zero.
  return { q: rad(q), roll: rad(stride * 0.023 * Math.sin(phase)),
    pitch: rad(stride * 0.032 * Math.cos(2 * phase)), yaw: rad(stride * 0.015 * Math.sin(phase)) };
}

export function createScenario(device: Device, config: ScenarioConfig) {
  if (device.source !== "simulation" || device.channel !== "file")
    throw Error("请使用已登记的仿真文件设备。");
  if (!device.serial || !/^3\.[1-9]\d*(?:\.\d+)?$/.test(device.firmware))
    throw Error("设备号或固件与 Go2 日志协议不匹配。");
  const c = config.mode === "normal" ? { ...config, injectionMinutes: 0, strength: 0 } : config;
  if (!joints.includes(c.part) || !Object.hasOwn(conditions, c.condition) ||
      !Object.hasOwn(modes, c.mode) || !periods.includes(c.seconds) ||
      !integer(c.normalMinutes, 1, 90) || !integer(c.seed, 0, 999999) ||
      (c.mode !== "normal" && (!integer(c.injectionMinutes, 1, 60) ||
                               !integer(c.strength, 10, 150))))
    throw Error("请核对部件、工况、时长、注入强度和种子。");

  const end = c.start + (c.normalMinutes + c.injectionMinutes) * minute;
  if (!integer(c.start, 0, 253402300799000) || end > Date.now())
    throw Error("请设置有效的历史时间，或清空起点自动倒推。");
  const step = c.seconds * 1000;
  const count = (end - c.start) / step;
  const parts = c.fullBody ? joints : [c.part];
  if (count * parts.length > maxSamples)
    throw Error("日志超过 12,000 条，请缩短时长或加大采样间隔。");
  const first = c.normalMinutes * minute / step;
  const injected = count - first;
  const ramp = c.mode === "heat" || c.mode === "friction";
  // The simulated failure is defined by the scenario, independent of alarm limits.
  const peak = ramp ? Math.floor(injected * 2 / 3) : 0;
  const faultAt = injected ? c.start + (first + peak) * step : null;
  const id = runId(device, c);
  const base = conditions[c.condition];
  const rows: Sample[] = [];
  let state = c.seed;
  function noise() {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    return state / 2147483648 - 1;
  }
  for (let i = 0; i < count; i++) {
    const j = i - first;
    const level = j < 0 ? 0 : !ramp ? 1 : Math.min(1, (j + 1) / (peak + 1));
    const pulse = c.mode === "pulse" && j % 6 >= 2 ? 0 : 1;
    const gain = level * pulse * c.strength / 100;
    const loaded = c.mode === "stall" || c.mode === "friction";
    const tempGain = ramp ? 48 : c.mode === "stall" ? 10 * Math.min(1, (j + 1) / injected) : 0;
    const value = +(base.temp + noise() * 0.35 + gain * tempGain).toFixed(2);
    const current = +(base.amps + noise() * 0.18 + gain * (c.mode === "heat" ? 0 : 16)).toFixed(2);
    const torque = +(base.torque + noise() * 0.22 + (loaded ? gain * 21 : 0)).toFixed(2);
    const time = c.start + i * step;
    const stamp = new Date(time).toISOString();
    const phase = 2 * Math.PI * (i * c.seconds * 1.37 % 1);
    for (const [slot, part] of parts.entries()) {
      const eventId = id + "-" + i.toString(36) + (c.fullBody ? "-" + slot.toString(36) : "");
      const motion = c.fullBody ? pose(phase, slot, c.condition !== "sim_stand") : {};
      // Separate the other motors' variation from the target's seeded fault trace.
      const variation = Math.sin(phase + slot);
      const values = part === c.part ? { value, current, torque } : {
        value: +(base.temp + 0.32 * variation).toFixed(2),
        current: +(base.amps + 0.16 * variation).toFixed(2),
        torque: +(base.torque + 0.21 * variation).toFixed(2),
      };
      const raw = JSON.stringify({
        event_id: eventId, sequence: i, device_sn: device.serial, firmware: device.firmware,
        vendor: "unitree", model: "go2", protocol_version: "motor-log-v2",
        occurred_at: stamp, received_at: stamp, component_hint: part,
        payload_inline: JSON.stringify({
          temperature: values.value, current: values.current, torque: values.torque,
          operating_condition: c.condition, axis_convention: "standard", simulation: true, ...motion,
        }),
      });
      rows.push({ id: eventId, part, time, ...values, ...motion,
        device: device.serial, firmware: device.firmware, raw });
    }
  }
  return { id, rows, config: c, injectionStart: c.start + first * step, faultAt, end };
}

export type Scenario = ReturnType<typeof createScenario>;
