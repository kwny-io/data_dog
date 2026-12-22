"use client";
import { useEffect, useRef, useState } from "react";
import { parseLog } from "./DeviceCheck";
import { Button } from "./ui/primitives";
import {
  exampleRun,
  mergeSamples,
  maxSamples,
  type Sample,
} from "@/lib/telemetry-replay";

type LocalHandle = { getFile(): Promise<File> };
type Picker = () => Promise<LocalHandle[]>;
type Input = {
  rows: Sample[];
  name: string;
  handle?: LocalHandle;
  offset: number;
  anchor: string;
  mode: "demo" | "replay" | "live";
};
const cap = 4 * 1024 * 1024;
const anchor = (file: File, offset: number) =>
  file.slice(Math.max(0, offset - 80), offset).text();

async function load(file: File, handle?: LocalHandle): Promise<Input> {
  const from = handle ? Math.max(0, file.size - cap) : 0;
  if (!handle && file.size > cap)
    throw new Error("回放文件超过 4 MiB，请先按时间拆分。");
  let text = await file.slice(from).text();
  const offset = handle
    ? file.size - new Blob([text.slice(text.lastIndexOf("\n") + 1)]).size
    : file.size;
  if (handle) text = text.slice(0, text.lastIndexOf("\n") + 1);
  if (from) text = text.slice(text.indexOf("\n") + 1);
  if (!text.trim()) throw new Error("暂未发现完整记录，跟读文件每行需要换行符。");
  const rows = mergeSamples([], parseLog(text, Infinity));
  return {
    rows,
    offset,
    handle,
    anchor: await anchor(file, offset),
    name: file.name,
    mode: handle ? "live" : "replay",
  };
}

export function SourceWizard({
  onRows,
}: {
  onRows: (rows: Sample[], source: string) => void;
}) {
  const [preview, setPreview] = useState<Input>();
  const [status, setStatus] = useState("");
  const [busy, setBusy] = useState(false);
  const [active, setActive] = useState(false);
  const [device, setDevice] = useState("");
  const generation = useRef(0);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  function stop() {
    generation.current++;
    if (timer.current) clearTimeout(timer.current);
  }
  useEffect(() => () => stop(), []);
  async function choose(type: Input["mode"], file?: File) {
    stop();
    setBusy(true);
    setActive(false);
    setPreview(undefined);
    setDevice("");
    setStatus("");
    onRows([], "");
    try {
      let next: Input;
      if (type === "demo") {
        next = {
          rows: exampleRun(),
          name: "内置升温、回落与突发过热",
          mode: "demo",
          offset: 0,
          anchor: "",
        };
      } else if (file) next = await load(file);
      else {
        const win = window as Window & { showOpenFilePicker?: Picker };
        if (!win.showOpenFilePicker)
          throw new Error(
            "当前环境不支持持续跟读，请在本机 Chromium 浏览器中打开，或选择文件回放。",
          );
        const handle = (await win.showOpenFilePicker())[0];
        if (!handle) return;
        next = await load(await handle.getFile(), handle);
      }
      setPreview(next);
      setDevice(next.rows.find((p) => p.device)?.device ?? "");
    } catch (e) {
      setStatus(e instanceof Error ? e.message : "文件读取失败");
    } finally {
      setBusy(false);
    }
  }
  function start(source: Input) {
    stop();
    const gen = generation.current;
    let current = source;
    const label =
      source.mode === "live"
        ? "真机文件跟读"
        : source.mode === "demo"
          ? "内置仿真"
          : "离线回放";
    const show = () =>
      onRows(current.rows, label + " · " + (device.trim() || source.name));
    show();
    if (!source.handle) {
      setStatus("已加载。拖动时间轴可查看任意采样时刻。");
      return;
    }
    const handle = source.handle;
    setActive(true);
    setStatus("等待文件追加。仅在页面打开时采集。");
    const poll = async () => {
      try {
        const file = await handle.getFile();
        if (
          file.size < current.offset ||
          (await anchor(file, current.offset)) !== current.anchor
        )
          throw new Error("文件已被替换或截断，请重新选择并核对设备。");
        const text = await file.slice(current.offset, current.offset + cap).text();
        const complete = text.slice(0, text.lastIndexOf("\n") + 1);
        if (!complete && file.size - current.offset >= cap)
          throw new Error("记录缺少换行或过大。");
        if (complete) {
          const batch = parseLog(complete, Infinity);
          if (batch.some((p) => p.device && p.device !== device.trim()))
            throw new Error("设备号发生变化，请重新预览。");
          const offset = current.offset + new Blob([complete]).size;
          current = {
            ...current,
            rows: mergeSamples(current.rows, batch),
            offset,
            anchor: await anchor(file, offset),
          };
          if (gen !== generation.current) return;
          setPreview(current);
          show();
          setStatus(
            "最近读取 " +
              new Date().toLocaleTimeString() +
              " · 新增 " +
              batch.length +
              " 行",
          );
        }
        if (gen === generation.current) timer.current = setTimeout(poll, 2000);
      } catch (e) {
        if (gen !== generation.current) return;
        stop();
        setActive(false);
        setStatus(
          "跟读已停止 · " + (e instanceof Error ? e.message : "请检查文件权限"),
        );
      }
    };
    void poll();
  }
  const identity = preview?.rows.find((p) => p.device)?.device;
  return (
    <div className="space-y-3 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-ink-muted text-xs">
          设备 · Unitree Go2 / motor-log-v2
        </span>
        <Button size="sm" disabled={active || busy} onClick={() => choose("demo")}>
          内置仿真
        </Button>
        <label className="border-rule-strong cursor-pointer rounded-md border px-3 py-1.5">
          选择回放文件
          <input
            className="sr-only"
            type="file"
            disabled={active || busy}
            accept=".jsonl,.log,.ndjson,.txt"
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) void choose("replay", f);
              e.target.value = "";
            }}
          />
        </label>
        <Button size="sm" disabled={active || busy} onClick={() => choose("live")}>
          选择真机日志跟读
        </Button>
      </div>
      <p className="text-ink-muted text-xs">
        支持单台设备持续写入的 UTF-8 JSONL。每 2 秒读取新增行，保留最近 {maxSamples}{" "}
        条。只读本地文件，不上传、不写入仿真库。切换来源会清空当前回放。
      </p>
      {preview && (
        <div className="border-rule flex flex-wrap items-center gap-3 rounded-lg border p-3">
          <div className="min-w-52 flex-1 break-all">
            <div>
              {preview.name} · 固件 {preview.rows[0]?.firmware}
            </div>
            <p className="text-ink-muted text-xs">
              格式通过 · {preview.rows.length} 条 ·{" "}
              {new Set(preview.rows.map((p) => p.part)).size} 个部件 · 最新{" "}
              {preview.rows.at(-1)?.value} °C
            </p>
          </div>
          {preview.mode === "live" && (
            <label>
              设备号{" "}
              <input
                className="border-rule bg-panel w-36 rounded border p-1"
                maxLength={80}
                value={device}
                disabled={active || !!identity}
                onChange={(e) => setDevice(e.target.value)}
              />
            </label>
          )}
          {active ? (
            <Button
              onClick={() => {
                stop();
                setActive(false);
                setStatus("已停止，保留本次数据。");
              }}
            >
              停止采集
            </Button>
          ) : (
            <Button
              variant="primary"
              disabled={preview.mode === "live" && !device.trim()}
              onClick={() => start(preview)}
            >
              {preview.mode === "live" ? "确认开始采集" : "开始回放"}
            </Button>
          )}
          <Button
            size="sm"
            disabled={active}
            onClick={() => {
              const url = URL.createObjectURL(
                new Blob([preview.rows.map((p) => p.raw).join("\n") + "\n"], {
                  type: "application/x-ndjson",
                }),
              );
              const a = document.createElement("a");
              a.href = url;
              a.download = preview.mode + "-go2.jsonl";
              a.click();
              setTimeout(() => URL.revokeObjectURL(url), 1000);
            }}
          >
            保存回放文件
          </Button>
        </div>
      )}
      <p role="status" className="text-ink-muted text-xs">
        {busy ? "正在检查文件…" : status}
      </p>
    </div>
  );
}
