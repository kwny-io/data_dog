/** Local replay uses event time throughout. Predicted crossing times are never failure labels. */
export interface Sample {
  id: string;
  part: string;
  time: number;
  value: number;
  current?: number;
  torque?: number;
  q?: number;
  roll?: number;
  pitch?: number;
  yaw?: number;
  device: string;
  firmware: string;
  raw: string;
}
export const maxSamples = 12000;
export const minute = 60_000;

export function mergeSamples(current: Sample[], batch: Sample[]) {
  const seen = new Map(current.map((p) => [p.id, p]));
  const devices = new Set<string>();
  for (const p of batch) {
    const old = seen.get(p.id);
    if (old && old.raw !== p.raw)
      throw new Error("同一事件编号对应不同记录，已停止混合采集。");
    seen.set(p.id, p);
  }
  const rows = Array.from(seen.values());
  for (const row of rows) if (row.device) devices.add(row.device);
  if (devices.size > 1) throw new Error("发现不同设备号，请选择单台设备的日志。");
  if (new Set(rows.map((r) => r.firmware)).size > 1)
    throw new Error("固件版本发生变化，请分开回放。");
  return rows.sort((a, b) => a.time - b.time).slice(-maxSamples);
}

export function byPart(samples: Sample[]) {
  const groups = new Map<string, Map<number, Sample>>();
  for (const p of samples) {
    const group = groups.get(p.part) ?? new Map<number, Sample>();
    group.set(p.time, p);
    groups.set(p.part, group);
  }
  return Array.from(groups, ([part, points]) => ({
    part,
    rows: Array.from(points.values()),
  }));
}

function median(values: number[]) {
  if (!values.length) return null;
  values.sort((a, b) => a - b);
  return (
    (values[Math.floor(values.length / 2)]! +
      values[Math.floor((values.length - 1) / 2)]!) /
    2
  );
}

// Bounded rolling Theil–Sen, 6–12 distinct samples. No look-ahead.
export function crossing(
  rows: Sample[],
  i: number,
  threshold: number,
  horizon: number,
) {
  const now = rows[i];
  if (!now || i < 5 || now.value >= threshold) return null;
  const start = Math.max(0, i - 11);
  const slopes: number[] = [];
  for (let a = start; a < i; a++)
    for (let b = a + 1; b <= i; b++) {
      const l = rows[a]!,
        r = rows[b]!;
      if (r.time > l.time) slopes.push((r.value - l.value) / (r.time - l.time));
    }
  if (!slopes.length || slopes.filter((v) => v > 0).length < slopes.length * 0.75)
    return null;
  const slope = median(slopes);
  if (!slope || slope <= 0) return null;
  const eta = (threshold - now.value) / slope;
  return eta <= horizon ? eta : null;
}

export function assess(rows: Sample[], threshold: number, horizon: number) {
  type Mark = { time: number; label: string; value: number };
  const timeline: Mark[] = [];
  const leads: number[] = [];
  const errors: number[] = [];
  let alarm: { time: number; target: number } | null = null;
  let falseAlarms = 0,
    missed = 0,
    above = false,
    warming = false;
  for (const [i, p] of rows.entries()) {
    const mark = (label: string) =>
      timeline.push({ label, time: p.time, value: p.value });
    if (alarm && p.time > alarm.time + horizon) {
      falseAlarms++;
      alarm = null;
      mark("预警到期，未观测到越线");
    }
    if (p.value >= threshold) {
      if (!above) {
        if (alarm) {
          leads.push(p.time - alarm.time);
          errors.push(Math.abs(p.time - alarm.target));
          mark("越线 · 预警命中");
        } else if (i > 0) {
          missed++;
          mark("越线 · 未提前预警");
        } else mark("回放开始已越线");
      }
      above = true;
      alarm = null;
      warming = false;
      continue;
    }
    if (above) mark("回落至阈值以下");
    above = false;
    const eta = crossing(rows, i, threshold, horizon);
    if (eta !== null && !alarm && !warming) {
      alarm = { time: p.time, target: p.time + eta };
      mark("首次预警");
    }
    warming = eta !== null;
  }
  const last = rows[rows.length - 1]!;
  const eta = crossing(rows, rows.length - 1, threshold, horizon);
  const margin = threshold - last.value;
  // Relative to a 20 °C warning band. This score is unrelated to physical life expectancy.
  const score = Math.max(
    0,
    Math.min(100, Math.round((100 * margin) / 20)) - (eta !== null ? 15 : 0),
  );
  return {
    last,
    eta,
    score,
    timeline,
    hits: leads.length,
    missed,
    falseAlarms,
    pending: Boolean(alarm),
    medianLead: median(leads),
    meanError: errors.length ? errors.reduce((s, v) => s + v, 0) / errors.length : null,
  };
}

export function exampleRun() {
  const samples: Sample[] = [];
  for (let i = 0; i < 85; i++) {
    for (const leg of ["front_left", "front_right", "rear_left", "rear_right"]) {
      for (const axis of ["hip", "thigh", "knee"]) {
        const part = "joint_motor." + leg + "_" + axis;
        let value = 52 + Math.sin(i / 4) * 2 + (axis === "hip" ? 2 : 0);
        if (leg === "front_left" && axis === "hip")
          value =
            i <= 26
              ? 61 + i * 1.5
              : i < 43
                ? 100 - (i - 26) * 2
                : 66 + Math.max(0, i - 61) * 1.07;
        if (leg === "rear_right" && axis === "knee")
          value = i >= 53 && i < 57 ? 98 : 60;
        if (leg === "front_right" && axis === "thigh") value = i < 12 ? 65 + 2 * i : 62;
        const time = Date.UTC(2026, 8, 13, 10, i);
        const stamp = new Date(time).toISOString();
        const id = part + "-" + i;
        value = Number(value.toFixed(1));
        const phase = Math.sin(
          i * 0.47 + (["front_left", "rear_right"].includes(leg) ? 0 : Math.PI),
        );
        const motion = {
          q:
            axis === "hip"
              ? 0.06 * phase
              : axis === "thigh"
                ? 0.83 + 0.22 * phase
                : -1.7 - 0.28 * phase,
          roll: Math.sin(i * 0.4) * 0.04,
          pitch: 0.04 * phase,
          yaw: 0,
          torque: +(4 * phase).toFixed(2),
          current: +(3 + Math.abs(phase) * 2 + Math.max(0, value - 75) * 0.28).toFixed(
            2,
          ),
        };
        const raw = JSON.stringify({
          event_id: id,
          sequence: samples.length,
          device_sn: "SIM-GO2",
          vendor: "unitree",
          model: "go2",
          protocol_version: "motor-log-v2",
          firmware: "3.2.1",
          occurred_at: stamp,
          received_at: stamp,
          component_hint: part,
          payload_inline: JSON.stringify({
            temperature: value, operating_condition: "sim_walk", simulation: true, ...motion,
          }),
        });
        samples.push({
          ...motion,
          id,
          part,
          time,
          value,
          device: "SIM-GO2",
          firmware: "3.2.1",
          raw,
        });
      }
    }
  }
  return samples;
}
