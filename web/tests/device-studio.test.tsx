import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { DeviceStudio } from "@/components/DeviceStudio";
import {
  assess,
  byPart,
  exampleRun,
  mergeSamples,
  minute,
} from "@/lib/telemetry-replay";
import { parseLog } from "@/components/DeviceCheck";

it("reads only complete appended lines after explicit start and stops on demand", async () => {
  const [a, b] = exampleRun();
  let data = a!.raw + "\n" + b!.raw.slice(0, 20);
  const getFile = vi.fn(async () => {
    const content = data;
    return {
      name: "sim.jsonl",
      size: content.length,
      slice: (from: number, to?: number) => ({
        text: async () => content.slice(from, to),
      }),
    };
  });
  vi.stubGlobal("showOpenFilePicker", async () => [{ getFile }]);
  try {
    const user = userEvent.setup();
    render(<DeviceStudio />);
    await user.click(screen.getByText("选择真机日志跟读"));
    expect(await screen.findByText(/格式通过 · 1 条/)).toBeInTheDocument();
    expect(screen.queryByLabelText("回放时间")).toBeNull();
    data = a!.raw + "\n" + b!.raw + "\n";
    await user.click(screen.getByText("确认开始采集"));
    expect(await screen.findByText(/新增 1 行/)).toBeInTheDocument();
    expect(screen.getByText(/格式通过 · 2 条/)).toBeInTheDocument();
    await user.click(screen.getByText("停止采集"));
    expect(screen.getByText(/已停止，保留本次/)).toBeInTheDocument();
  } finally {
    vi.unstubAllGlobals();
  }
});

it("deduplicates a replay, prevents mixing devices and recognizes completed vs censored episodes", () => {
  const rows = exampleRun();
  const first = rows[0]!;
  expect(mergeSamples(rows, [first])).toHaveLength(rows.length);
  expect(() => mergeSamples(rows, [{ ...first, id: "new", device: "#2" }])).toThrow(
    "设备号",
  );
  const groups = byPart(parseLog(rows.map((r) => r.raw).join("\n"), Infinity));
  expect(groups).toHaveLength(12);
  const reports = groups.map((g) => assess(g.rows, 95, 10 * minute));
  expect(reports.some((r) => r.hits === 1 && r.pending)).toBe(true);
  expect(reports.some((r) => r.missed === 1)).toBe(true);
  expect(reports.some((r) => r.falseAlarms === 1)).toBe(true);
  expect(assess(groups[0]!.rows.slice(0, 16), 95, 10 * minute).falseAlarms).toBe(0);
});
it("opens an interactive replay only after the preview is accepted", async () => {
  const user = userEvent.setup();
  render(<DeviceStudio />);
  await user.click(screen.getByText("内置仿真"));
  expect(screen.queryByText("热健康分")).toBeNull();
  await user.click(screen.getByText("开始回放"));
  expect(screen.getByText("故障时间轴与证据")).toBeInTheDocument();
  expect(screen.getByLabelText("选择部件")).toBeInTheDocument();
  expect(screen.getByLabelText("回放时间")).toHaveValue("84");
  expect(screen.getByText(/预计 .* 后越线/)).toBeInTheDocument();
});
