import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import SingleTrialPage from "@/app/single-trial/page";
import recorded from "@/lib/single-trial-example.json";
import { parseSingleTrialReport } from "@/lib/single-trial";

it("opens a CLI report as an explicit example, then distinguishes a local file", async () => {
  render(<SingleTrialPage />);
  fireEvent.click(screen.getByRole("button", { name: "查看仿真示例" }));
  expect(screen.getByText("内置仿真示例")).toBeVisible();
  expect(screen.getByText("4 / 4")).toBeVisible();
  expect(screen.getByText("99.17%")).toBeVisible();
  expect(screen.getByText("0 秒")).toBeVisible();
  expect(screen.getByText("8 °C")).toBeVisible();
  expect(screen.getByText("1,800 / 1,800")).toBeVisible();
  const file = new File([JSON.stringify(recorded)], "simulation.json", { type: "application/json" });
  fireEvent.change(screen.getByLabelText("选择联调报告"), { target: { files: [file] } });
  expect(await screen.findByText("导入的仿真报告")).toBeVisible();
  expect(screen.queryByText("内置仿真示例")).toBeNull();
  expect(screen.getByText("99.17%")).toBeVisible();
});

it("rejects impossible readings even when the top-level result says pass", () => {
  const read = (data: unknown) => parseSingleTrialReport(JSON.stringify(data));
  expect(read(recorded).ok).toBe(true);
  for (const patch of [
    { hz: 10 }, { seconds: 20 }, { seconds: 10.01 },
    { soak: { ...recorded.soak, restarts: 0 } },
    { soak: { ...recorded.soak, simulated_seconds: 31 } },
    { soak: { ...recorded.soak, stored: 1799, missing: 1 } },
  ]) {
    expect(() => read({ ...recorded, ...patch })).toThrow();
  }
  for (const patch of [
    { current_available: true }, { detected: true }, { calibration_outliers: 13 }, { frames: 49 },
  ]) {
    const cases = recorded.cases.map(row => row.scenario === "nominal" ? { ...row, ...patch } : row);
    expect(() => read({ ...recorded, cases })).toThrow();
  }
});
