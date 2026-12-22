"use client";
import { useEffect, useRef, useState } from "react";
import { renderer, type Channel, type Pin } from "@/lib/go2-renderer";
import { componentName } from "@/lib/vocabulary";
import type { Sample } from "@/lib/telemetry-replay";
import { MotorMap } from "./MotorMap";

const channels = {
  temperature: ["温度", "°C"],
  current: ["电流", "A"],
  torque: ["扭矩", "N·m"],
} as const;

// Only interpolate the rendered pose between two valid, nearby observations.
// Readouts, thresholds and the event timeline always use actual measurements.
function blendPose(previous: Sample[], target: Sample[]) {
  const old = new Map(previous.map((s) => [s.part, s]));
  const from = target.map((next) => {
    const last = old.get(next.part);
    const dt = last ? next.time - last.time : 0;
    return last && dt > 0 && dt <= 2000 ? last : undefined;
  });
  if (!from.some(Boolean)) return;
  return (t: number) => target.map((next, i) => {
    const last = from[i];
    if (!last) return next;
    const point = { ...next };
    for (const key of ["q", "roll", "pitch", "yaw"] as const) {
      const start = last[key], end = next[key];
      if (start == null || end == null) continue;
      // IMU angles wrap at +/- pi, while the motor travel is constrained.
      const delta = end - start;
      point[key] = start + t * (key === "q" ? delta : Math.atan2(Math.sin(delta), Math.cos(delta)));
    }
    return point;
  });
}

function degrees(value?: number) {
  return value == null ? "—" : ((value * 180) / Math.PI).toFixed(1) + "°";
}

export function Go2Twin({
  points,
  smooth = false,
  selected,
  onSelect,
  limit,
  current,
  torque,
}: {
  points: Sample[];
  smooth?: boolean;
  selected: string;
  onSelect: (part: string) => void;
  limit: number;
  current?: number | null;
  torque?: number | null;
}) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const displayed = useRef<Sample[]>([]);
  const drag = useRef<number | null>(null);
  const [channel, pick] = useState<Channel>("temperature");
  const [yaw, setYaw] = useState(32);
  const [pins, setPins] = useState<Pin[]>([]);
  const [error, setError] = useState("");
  const [model, setModel] = useState<Awaited<ReturnType<typeof renderer>>>();
  useEffect(() => {
    let active = true,
      dispose: (() => void) | undefined;
    renderer(canvas.current!)
      .then((m) => {
        if (active) {
          setModel(m);
          dispose = m.dispose;
        } else m.dispose();
      })
      .catch(() => {
        if (active) setError("三维加速不可用，当前使用简化关节示意图。");
      });
    return () => {
      active = false;
      dispose?.();
    };
  }, []);
  const threshold =
    channel === "temperature" ? limit : channel === "current" ? current : torque;
  useEffect(() => {
    if (!model) return;
    const draw = (pose: Sample[]) => {
      displayed.current = pose;
      setPins(
        model.draw({
          points: pose,
          selected,
          channel,
          yaw: (-yaw * Math.PI) / 180,
          elevation: 0.32,
          limit: threshold ?? undefined,
        }),
      );
    };
    const interpolate = smooth && !window.matchMedia("(prefers-reduced-motion: reduce)").matches
      ? blendPose(displayed.current, points)
      : undefined;
    if (!interpolate) {
      draw(points);
      return;
    }
    const start = performance.now();
    let handle: number;
    const next = (now: number) => {
      const t = Math.min(1, Math.max(0, (now - start) / 240));
      draw(t === 1 ? points : interpolate(t));
      if (t < 1) handle = requestAnimationFrame(next);
    };
    handle = requestAnimationFrame(next);
    return () => cancelAnimationFrame(handle);
  }, [points, selected, channel, yaw, model, threshold, smooth]);
  const actual = points.find((p) => p.part === selected);
  const value = channel === "temperature" ? actual?.value : actual?.[channel];
  const joints = points.filter((p) => p.q != null).length;
  const imu = points.filter((p) => p.roll != null || p.pitch != null || p.yaw != null)
    .sort((a, b) => b.time - a.time)[0];
  return (
    <div className="min-w-0 space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <select
          aria-label="关节指标"
          className="border-rule bg-panel rounded border p-1"
          value={channel}
          onChange={(e) => pick(e.target.value as Channel)}
        >
          {Object.entries(channels).map(([key, [label]]) => (
            <option key={key} value={key}>
              {label}
            </option>
          ))}
        </select>
        <span>
          {value == null ? "未采集" : value.toFixed(2) + " " + channels[channel][1]} ·{" "}
          {threshold ? "阈值 " + threshold : "未设阈值"}
        </span>
      </div>
      {error ? (
        <>
          <MotorMap
            values={new Map(points.map((p) => [p.part, p.value]))}
            selected={selected}
            threshold={limit}
            onSelect={onSelect}
          />
          <p className="text-ink-muted text-xs">{error}简化图仅显示温度。</p>
        </>
      ) : (
        <div
          className="relative overflow-hidden rounded-xl text-white"
          style={{
            background: "radial-gradient(ellipse at center,#314b67,#0c192e 80%)",
          }}
        >
          <div className="flex justify-between px-4 pt-3 text-xs">
            <span>GO2 · {joints ? joints + " 个角度读数" : "参考站姿"}</span>
            <button onClick={() => setYaw(32)}>复位视角</button>
          </div>
          <div className="relative">
            <canvas
              ref={canvas}
              width="1050"
              height="707"
              aria-label="Go2 三维关节模型"
              className="block w-full cursor-grab touch-none"
              onPointerDown={(e) => {
                drag.current = e.clientX;
                e.currentTarget.setPointerCapture(e.pointerId);
              }}
              onPointerMove={(e) => {
                if (drag.current !== null) {
                  const dx = e.clientX - drag.current;
                  drag.current = e.clientX;
                  setYaw((a) => (a + dx + 720) % 360);
                }
              }}
              onLostPointerCapture={() => {
                drag.current = null;
              }}
            />
            {pins.map((p) => (
              <button
                key={p.key}
                title={
                  componentName(p.key) +
                  " · " +
                  (p.value == null ? "未采集" : p.value + " " + channels[channel][1])
                }
                onClick={() => onSelect(p.key)}
                style={{
                  position: "absolute",
                  left: p.x + "%",
                  top: p.y + "%",
                  transform: "translate(-50%,-50%)",
                  width: 13,
                  height: 13,
                  borderRadius: 12,
                  background:
                    p.value == null
                      ? "#71859e"
                      : threshold && Math.abs(p.value) >= threshold
                        ? "#ff5d62"
                        : threshold && Math.abs(p.value) >= 0.9 * threshold
                          ? "#ffbd58"
                          : "#0cc4ac",
                  border: "2px solid #10203c",
                  boxShadow: selected === p.key ? "0 0 0 3px #fff" : "none",
                }}
              />
            ))}
          </div>
          <div className="flex items-center gap-3 px-4 pb-3 text-xs">
            <input
              type="range"
              aria-label="旋转模型"
              min="0"
              max="360"
              value={yaw}
              onChange={(e) => setYaw(+e.target.value)}
            />
            拖动旋转 · 点击关节
          </div>
        </div>
      )}
      <p className="text-ink-muted text-xs">
        角度按弧度映射。缺失关节使用参考站姿。
        {actual?.q != null ? "所选关节 " + degrees(actual.q) : ""}
        {smooth && " · 姿态平滑显示，数值来自原始采样"}
      </p>
      <p className="text-ink-muted text-xs tabular-nums">
        IMU · {imu
          ? "横滚 " + degrees(imu.roll) + " · 俯仰 " + degrees(imu.pitch) + " · 偏航 " + degrees(imu.yaw)
          : "未采集"}
      </p>
    </div>
  );
}
