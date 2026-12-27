/** The launcher exports a small summary, never a raw telemetry stream. */
export const MAX_REPORT_BYTES = 256 * 1024;
export const SCENARIOS = ["nominal", "offset", "gap", "hot"] as const;
export type Scenario = (typeof SCENARIOS)[number];
export const scenarioLabels: Record<Scenario, string> = {
  nominal: "正常采样",
  offset: "温度偏移",
  gap: "采样中断",
  hot: "过热告警",
};

export class TrialReportError extends Error {}

function check(condition: unknown, message: string): asserts condition {
  if (!condition) throw new TrialReportError(message);
}

function object(value: unknown): Record<string, unknown> {
  check(value && typeof value === "object" && !Array.isArray(value), "报告结构不完整，请重新导出。");
  return value as Record<string, unknown>;
}

function flag(value: unknown, label: string) {
  check(typeof value === "boolean", `${label}的状态无效。`);
  return value;
}

function number(value: unknown, label: string, positive = false) {
  check(typeof value === "number" && value <= Number.MAX_SAFE_INTEGER &&
    (positive ? value > 0 : value >= 0), `${label}数值无效。`);
  return value;
}

function count(value: unknown, label: string, positive = false) {
  const n = number(value, label, positive);
  check(Number.isSafeInteger(n), `${label}必须为整数。`);
  return n;
}

function readCase(row: Record<string, unknown>, scenario: Scenario) {
  const name = scenarioLabels[scenario];
  const expected = count(row.expected, name + "预期记录数", true);
  const unique = count(row.unique, name + "去重记录数");
  const missing = count(row.missing, name + "缺测数");
  const coverage = number(row.coverage, name + "覆盖率");
  check(unique + missing === expected, `${name}的去重数与缺测数合计不等于预期记录数。`);
  // Allow the exporter to round its ratio. Never coerce a percentage into a ratio.
  check(coverage <= 1 && Math.abs(coverage - unique / expected) <= 0.0001,
    `${name}的覆盖率无效或与记录数不符。`);
  const detected = flag(row.detected, name + "告警检测");
  const delay = row.delay_s === null ? null : number(row.delay_s, name + "检测耗时");
  check(detected || delay === null, `${name}未检出告警，不能同时记录检测耗时。`);
  return {
    scenario,
    ok: flag(row.ok, name),
    frames: count(row.frames, name + "帧数"),
    expected, unique, missing, coverage, detected,
    duplicates: count(row.duplicates, name + "重复数"),
    clock_errors: count(row.clock_errors, name + "时钟错误数"),
    calibration_outliers: count(row.calibration_outliers, name + "校准离群数"),
    max_abs_temperature_bias_c: row.max_abs_temperature_bias_c === null
      ? null : number(row.max_abs_temperature_bias_c, name + "最大温度偏差"),
    current_available: flag(row.current_available, name + "电流可用性"),
    delay_s: delay,
  };
}

function readSoak(row: Record<string, unknown>) {
  check(row.mode === "accelerated", "无法识别连续写入模式，请导入加速仿真报告。");
  const expected = count(row.expected, "连续写入预期数", true);
  const stored = count(row.stored, "连续写入入库数");
  const missing = count(row.missing, "连续写入缺测数");
  check(stored + missing === expected, "连续写入的入库数与缺测数合计不等于预期记录数。");
  return {
    mode: row.mode,
    ok: flag(row.ok, "连续写入"),
    simulated_seconds: number(row.simulated_seconds, "仿真时长", true),
    elapsed_seconds: number(row.elapsed_seconds, "实际耗时"),
    expected, stored, missing,
    duplicates: count(row.duplicates, "连续写入重复数"),
    restarts: count(row.restarts, "重启次数"),
  };
}

/** Project only known fields. Input text, filenames and parser exceptions never reach the UI. */
export function parseSingleTrialReport(text: string) {
  check(text.length <= MAX_REPORT_BYTES, "报告过大，请选择不超过 256 KiB 的 JSON 文件。");
  let raw: unknown;
  try {
    raw = JSON.parse(text.replace(/^\uFEFF/, ""));
  } catch {
    throw new TrialReportError("无法解析 JSON，请选择启动台导出的完整报告。");
  }
  const report = object(raw);
  check(report.schema === "data_dog.single_trial.v1", "报告版本不匹配，请从启动台的「单机联调」重新导出。");
  check(report.source === "simulation", "此页仅支持仿真报告，不能导入现场数据。");
  check(typeof report.serial === "string" && /^[\p{L}\p{N}._-]{1,80}$/u.test(report.serial),
    "仿真设备编号无效。");
  const required = "报告应包含正常采样、温度偏移、采样中断和过热告警四个场景，各一次。";
  check(Array.isArray(report.cases) && report.cases.length === SCENARIOS.length, required);
  const rows = report.cases.map(object);
  const cases = SCENARIOS.map(scenario => {
    const row = rows.find(item => item.scenario === scenario);
    check(row, required);
    return readCase(row, scenario);
  });
  const soak = readSoak(object(report.soak));
  const ok = flag(report.ok, "总结果");
  check(ok === (cases.every(item => item.ok) && soak.ok),
    "总结果与各场景或连续写入的结果不一致，请重新导出。");
  const seconds = count(report.seconds, "单场景时长", true);
  const hz = count(report.hz, "采样频率", true);
  check(hz === 5 && seconds >= 10 && seconds <= 60, "采样频率或场景时长与当前演练不符。");
  for (const item of cases) {
    const label = scenarioLabels[item.scenario];
    check(item.frames === seconds * hz && item.expected === item.frames * 12 &&
      item.calibration_outliers <= 12, label + "的样本数与 12 个关节的采样计划不符。");
    if (!item.ok) continue;
    const gap = item.scenario === "gap";
    const shifted = item.scenario === "offset";
    const hot = item.scenario === "hot";
    check(item.detected === hot && !item.current_available &&
      (gap ? item.missing > 0 : item.missing === 0 && item.duplicates === 0 && item.clock_errors === 0) &&
      (shifted ? item.calibration_outliers > 0 : item.calibration_outliers === 0),
      label + "的指标与通过结论不符。");
  }
  check(Number.isSafeInteger(soak.simulated_seconds) && soak.expected === soak.simulated_seconds * hz * 12 &&
    (!soak.ok || (soak.missing === 0 && soak.restarts >= 1)), "连续写入的指标与演练时长或结果不符。");
  return {
    schema: report.schema, source: report.source, serial: report.serial, ok,
    seconds, hz,
    cases, soak,
  };
}

export type SingleTrialReport = ReturnType<typeof parseSingleTrialReport>;
