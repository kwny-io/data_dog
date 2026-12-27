import { fireEvent, render, screen, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import SingleTrialPage from "@/app/single-trial/page";
import { MAX_REPORT_BYTES, parseSingleTrialReport, TrialReportError } from "@/lib/single-trial";

function sample() {
  const base = {
    ok: true, frames: 50, expected: 600, unique: 600, missing: 0, duplicates: 0,
    clock_errors: 0, coverage: 1, detected: false, delay_s: null,
    calibration_outliers: 0, max_abs_temperature_bias_c: 0, current_available: false,
  };
  return {
    schema: "data_dog.single_trial.v1", source: "simulation", serial: "SIM-TEST-42",
    ok: true, seconds: 10, hz: 5,
    cases: [
      { ...base, scenario: "hot", detected: true, delay_s: 0.4 },
      { ...base, scenario: "nominal" },
      { ...base, scenario: "gap", unique: 570, missing: 30, coverage: 0.95 },
      { ...base, scenario: "offset", max_abs_temperature_bias_c: 4.5, calibration_outliers: 12 },
    ],
    soak: {
      ok: true, simulated_seconds: 30, elapsed_seconds: 3.5, expected: 1800,
      stored: 1800, duplicates: 0, missing: 0, restarts: 1, mode: "accelerated",
    },
  };
}

function choose(body: string) {
  const file = new File([body], "private-file.json", { type: "application/json" });
  fireEvent.change(screen.getByLabelText("选择联调报告"), { target: { files: [file] } });
}

it("accepts one dropped report at a time and uses the local parser", async () => {
  render(<SingleTrialPage />);
  const target = screen.getByRole("button", { name: /将 JSON 报告拖到这里/ });
  const file = new File([JSON.stringify(sample())], "trial.json", { type: "application/json" });
  fireEvent.drop(target, { dataTransfer: { files: [file, file] } });
  expect(screen.getByText(/请一次拖入一份/)).toBeVisible();
  fireEvent.drop(target, { dataTransfer: { files: [file] } });
  expect(await screen.findByText("SIM-TEST-42")).toBeVisible();
  expect(screen.queryByRole("alert")).toBeNull();
});

it("normalizes the four scenarios, removes unknown fields and allows intended faults", () => {
  const data = sample();
  const parsed = parseSingleTrialReport("\uFEFF" + JSON.stringify({
    ...data, raw: "hidden-token", cases: data.cases.map(c => ({ ...c, raw: "hidden-token" })),
    soak: { ...data.soak, url: "hidden-token" },
  }));
  expect(parsed.cases.map(c => c.scenario)).toEqual(["nominal", "offset", "gap", "hot"]);
  expect(JSON.stringify(parsed)).not.toContain("hidden-token");
  expect(parsed.ok).toBe(true);
});

it("rejects inconsistent verdicts in either direction, including a failed write exercise", () => {
  const data = sample();
  const invalid = [
    { ...data, ok: false },
    { ...data, soak: { ...data.soak, ok: false } },
    { ...data, cases: data.cases.map(c => ({ ...c, ok: c.scenario !== "hot" })) },
  ];
  for (const value of invalid) {
    expect(() => parseSingleTrialReport(JSON.stringify(value))).toThrow(/总结果/);
  }
});

it("rejects partial, duplicated or unsupported scenarios and malformed report headers", () => {
  const data = sample();
  const cases = data.cases;
  for (const patch of [
    { schema: "data_dog.single_trial.v2" }, { source: "live" }, { serial: " " },
    { seconds: 0 }, { hz: -1 }, { ok: 1 }, { cases: null }, { cases: cases.slice(1) },
    { cases: [...cases, cases[0]] }, { cases: [cases[1], ...cases.slice(1)] },
    { cases: [{ ...cases[0], scenario: "foreign" }, ...cases.slice(1)] },
    { soak: null }, { soak: { ...data.soak, restarts: 1.5 } },
    { soak: { ...data.soak, stored: 1799 } }, { soak: { ...data.soak, mode: "live" } },
  ]) {
    expect(() => parseSingleTrialReport(JSON.stringify({ ...data, ...patch }))).toThrow(TrialReportError);
  }
});

it("bounds every metric and distinguishes unavailable measurements from zero", () => {
  const data = sample();
  function load(patch: object) {
    return parseSingleTrialReport(JSON.stringify({
      ...data, cases: [{ ...data.cases[0], ...patch }, ...data.cases.slice(1)],
    }));
  }
  for (const patch of [
    { frames: -1 }, { clock_errors: 0.1 }, { calibration_outliers: null }, { current_available: "false" },
    { expected: 0 }, { unique: 601 }, { missing: 5 }, { duplicates: Number.MAX_SAFE_INTEGER + 1 },
    { coverage: -0.1 }, { coverage: 1.1 }, { coverage: 0.5 }, { detected: false },
    { delay_s: -0.1 }, { max_abs_temperature_bias_c: -1 }, { delay_s: undefined },
  ]) {
    expect(() => load(patch)).toThrow(TrialReportError);
  }
  expect(load({ delay_s: 0 }).cases[3]?.delay_s).toBe(0);
  expect(load({ delay_s: null, max_abs_temperature_bias_c: null }).cases[3]).toMatchObject({
    delay_s: null, max_abs_temperature_bias_c: null,
  });
  expect(() => parseSingleTrialReport(JSON.stringify(data).replace('"hz":5', '"hz":1e999'))).toThrow();
});

it("shows only imported figures, separates elapsed and simulated time, then clears locally", async () => {
  const network = vi.spyOn(globalThis, "fetch");
  try {
    render(<SingleTrialPage />);
    expect(screen.getByText(/打开启动台/)).toBeVisible();
    expect(screen.queryByRole("table")).toBeNull();
    choose(JSON.stringify({ ...sample(), raw: "no-display" }));
    expect(await screen.findByText("SIM-TEST-42")).toBeVisible();
    expect(screen.getByText("4 / 4")).toBeVisible();
    expect(screen.getByText("0.4 秒")).toBeVisible();
    expect(screen.getByText("95%")).toBeVisible();
    expect(screen.getByText("4.5 °C")).toBeVisible();
    const soak = within(screen.getByRole("region", { name: "连续写入" }));
    expect(soak.getByText("30 秒")).toBeVisible();
    expect(soak.getByText("3.5 秒")).toBeVisible();
    expect(screen.getByText(/不代表现场标定/)).toBeVisible();
    expect(document.body.textContent).not.toMatch(/no-display|private-file/);
    fireEvent.click(screen.getByRole("button", { name: "清空" }));
    expect(screen.queryByText("SIM-TEST-42")).toBeNull();
    expect(screen.queryByRole("table")).toBeNull();
    expect(network).not.toHaveBeenCalled();
  } finally {
    network.mockRestore();
  }
});

it("keeps valid failed results visible and identifies the items needing review", async () => {
  const data = sample();
  render(<SingleTrialPage />);
  choose(JSON.stringify({
    ...data, ok: false,
    cases: data.cases.map(c => ({
      ...c, ok: c.scenario !== "hot", delay_s: null, max_abs_temperature_bias_c: null,
    })),
    soak: { ...data.soak, ok: false, stored: 1798, missing: 2 },
  }));
  expect(await screen.findByText(/请复核过热告警、连续写入/)).toBeVisible();
  expect(screen.getByText("3 / 4")).toBeVisible();
  expect(screen.getAllByText("未记录").length).toBeGreaterThanOrEqual(2);
});

it("removes stale data on bad input, rejects oversized files and supports another choice", async () => {
  render(<SingleTrialPage />);
  const good = JSON.stringify(sample());
  choose(good);
  expect(await screen.findByText("SIM-TEST-42")).toBeVisible();
  choose("private-error-not-json");
  expect(await screen.findByRole("alert")).toHaveTextContent(/无法解析 JSON/);
  expect(document.body.textContent).not.toMatch(/SIM-TEST-42|private-error/);
  choose("A".repeat(MAX_REPORT_BYTES + 1));
  expect(screen.getByRole("alert")).toHaveTextContent(/256 KiB/);
  choose(good);
  expect(await screen.findByText("SIM-TEST-42")).toBeVisible();
  expect(screen.queryByRole("alert")).toBeNull();
});

it("ignores a late read from a cleared file after importing a new report", async () => {
  const { act } = await import("@testing-library/react");
  const readers: FileReader[] = [];
  const read = vi.spyOn(FileReader.prototype, "readAsText").mockImplementation(function (this: FileReader) {
    readers.push(this);
  });
  function finish(reader: FileReader, serial: string) {
    Object.defineProperty(reader, "result", { value: JSON.stringify({ ...sample(), serial }) });
    act(() => { reader.dispatchEvent(new ProgressEvent("load")); });
  }
  try {
    render(<SingleTrialPage />);
    choose("first");
    fireEvent.click(screen.getByRole("button", { name: "清空" }));
    choose("second");
    expect(readers).toHaveLength(2);
    finish(readers[1]!, "SIM-NEW");
    finish(readers[0]!, "SIM-OLD");
    expect(screen.getByText("SIM-NEW")).toBeVisible();
    expect(screen.queryByText("SIM-OLD")).toBeNull();
  } finally {
    read.mockRestore();
  }
});
