"use client";

import { useState } from "react";
import { Button, Panel } from "@/components/ui/primitives";
import { componentName } from "@/lib/vocabulary";

// Mirrors the bundled motor-log-v2 example only. No upload or device access.
export const example = JSON.stringify({
  event_id: "sim-example",
  occurred_at: "2026-10-01T10:00:00Z",
  received_at: "2026-10-01T10:00:01Z",
  sequence: 1,
  vendor: "unitree",
  model: "go2",
  firmware: "3.2.1",
  protocol_version: "motor-log-v2",
  component_hint: "joint_motor.front_left_hip",
  payload_inline: JSON.stringify({ temperature: 58, current: 6, mode: 0 }),
});

export function parseLog(text: string, limit = 20) {
  const lines = text.trim().split(/\r?\n/).slice(0, limit);
  if (!text.trim()) throw new Error("请提供至少一条完整的 JSON 日志。");
  const seen = new Set<string>();
  const samples: import("@/lib/telemetry-replay").Sample[] = [];
  for (const [i, line] of lines.entries()) {
    const fail = (msg: string): never => {
      throw new Error("第 " + (i + 1) + " 行 · " + msg);
    };
    const r = (() => {
      try {
        return JSON.parse(line);
      } catch {
        return fail("每行需要一个完整的 JSON 对象。");
      }
    })();
    for (const key of [
      "event_id",
      "occurred_at",
      "received_at",
      "component_hint",
      "firmware",
      "vendor",
      "model",
      "protocol_version",
    ]) {
      if (typeof r?.[key] !== "string" || !r[key].trim()) fail("缺少有效字段 " + key);
    }
    if (
      !Number.isInteger(r.sequence) ||
      !Number.isFinite(Date.parse(r.occurred_at)) ||
      !Number.isFinite(Date.parse(r.received_at))
    )
      fail("请检查序号和采样、接收时间。");
    if (seen.has(r.event_id)) fail("事件编号重复。");
    seen.add(r.event_id);
    if (
      r.vendor !== "unitree" ||
      r.model !== "go2" ||
      r.protocol_version !== "motor-log-v2"
    )
      fail("与内置 Go2 示例协议不匹配，请先适配日志格式。");
    if (!/^3\.\d+(?:\.\d+)?$/.test(r.firmware) || Number(r.firmware.split(".")[1]) < 1)
      fail("内置示例支持 3.1 至 4.0 之前的固件。");
    if (
      typeof r.payload_inline !== "string" ||
      new TextEncoder().encode(r.payload_inline).length > 65536
    )
      fail("payload_inline 需要是 64 KiB 内的 JSON 字符串。");
    const m = (() => {
      try {
        return JSON.parse(r.payload_inline);
      } catch {
        return fail("无法解析 payload_inline。");
      }
    })();
    if (!Number.isFinite(m?.temperature)) fail("未找到有效的 temperature 温度值。");
    if ("operating_condition" in m && (typeof m.operating_condition !== "string" ||
      Array.from(m.operating_condition).length > 40 || m.operating_condition.includes("\u0000"))) {
      fail("operating_condition 需为最多 40 个字符的工况名称。");
    }
    samples.push({
      id: r.event_id,
      part: r.component_hint,
      time: Date.parse(r.occurred_at),
      value: m.temperature,
      ...Object.fromEntries(
        ["q", "roll", "pitch", "yaw", "current", "torque"]
          .filter((k) => Number.isFinite(m[k]))
          .map((k) => [k, m[k]]),
      ),
      device: typeof r.device_sn === "string" ? r.device_sn.trim() : "",
      firmware: r.firmware,
      raw: line,
    });
  }
  return samples;
}

export function inspectLog(text: string) {
  const lines = parseLog(text);
  const temperatures = lines.map((r) => r.value);
  const parts = new Set(lines.map((r) => componentName(r.part)));
  return (
    lines.length +
    " 条样本格式通过 · " +
    [...parts].join("、") +
    " · " +
    Math.min(...temperatures) +
    " 至 " +
    Math.max(...temperatures) +
    " °C"
  );
}

export function DeviceCheck() {
  const [result, setResult] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function check(file?: File) {
    setBusy(true);
    setResult("");
    setError("");
    try {
      const limit = 2 * 1024 * 1024;
      let text = file ? await file.slice(0, limit).text() : example;
      if (file && file.size > limit)
        text = text.slice(0, Math.max(0, text.lastIndexOf("\n")));
      setResult((file ? "本地文件 · " : "仿真示例 · ") + inspectLog(text));
    } catch (e) {
      setError(e instanceof Error ? e.message : "无法读取文件");
    } finally {
      setBusy(false);
    }
  }
  return (
    <Panel
      title="日志格式参考与快速预检"
      subtitle="仅检查样本。持续跟读或完整回放请使用上方设备工作台。"
    >
      <div className="space-y-3 p-4 text-sm">
        <p>
          选择设备导出的 JSONL 文件，每行一条记录。预检文件开头 2 MiB 内的前 20
          行，对照内置 motor-log-v2 格式。
        </p>
        <div className="flex flex-wrap items-center gap-3">
          <input
            className="file:bg-primary file:text-on-primary max-w-full file:mr-3 file:cursor-pointer file:rounded-md file:px-3 file:py-2"
            aria-label="选择设备日志"
            type="file"
            accept=".jsonl,.log,.ndjson,.txt"
            disabled={busy}
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) void check(f);
              e.target.value = "";
            }}
          />
          <Button size="sm" disabled={busy} onClick={() => check()}>
            试用仿真样例
          </Button>
        </div>
        {error && (
          <p role="alert" className="text-warning">
            {error}
          </p>
        )}
        {result && (
          <div role="status" className="space-y-2">
            <p className="text-confirmed">{result}</p>
            <p className="text-ink-muted text-xs">
              下一步需核对设备身份、现场协议和持续写入的日志路径。格式通过不代表已连接真机。
            </p>
          </div>
        )}
        <details>
          <summary className="text-primary cursor-pointer">查看样例格式</summary>
          <pre className="p-3 text-xs break-all whitespace-pre-wrap">{example}</pre>
        </details>
      </div>
    </Panel>
  );
}
