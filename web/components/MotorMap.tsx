"use client";
import { useId, useRef, useState, type ReactNode } from "react";
import { componentName } from "@/lib/vocabulary";

type V = [number, number, number];
type Props = {
  values: Map<string, number>;
  threshold: number;
  selected: string;
  onSelect: (s: string) => void;
};

// Orthographic model: X is forward, Y is left, Z is up. Each motor rotates with its link.
export function MotorMap({ values, threshold, selected, onSelect }: Props) {
  const id = useId().replaceAll(":", "");
  const [yaw, rotate] = useState(32);
  const drag = useRef<{ x: number; yaw: number } | null>(null);
  const angle = (yaw * Math.PI) / 180;
  const sin = Math.sin(angle),
    cos = Math.cos(angle);
  function project([x, y, z]: V) {
    const depth = x * sin + y * cos;
    return {
      x: 220 + x * cos - y * sin,
      y: 214 - z * 0.94 + depth * 0.34,
      d: depth * 0.94 + z * 0.34,
    };
  }
  const layers: { d: number; node: ReactNode }[] = [];
  const marks: typeof layers = [];
  function block(center: V, size: V, colors: string[]) {
    const p = Array.from({ length: 8 }, (_, i) =>
      project(center.map((v, j) => v + ((i & (1 << j) ? 1 : -1) * size[j]!) / 2) as V),
    );
    for (const [i, face] of [
      [0, 1, 3, 2],
      [4, 5, 7, 6],
      [0, 1, 5, 4],
      [2, 3, 7, 6],
      [0, 2, 6, 4],
      [1, 3, 7, 5],
    ].entries()) {
      const corners = face.map((k) => p[k]!);
      layers.push({
        d: corners.reduce((s, v) => s + v.d, 0) / 4,
        node: (
          <polygon
            points={corners.map((v) => v.x + "," + v.y).join(" ")}
            fill={colors[i % colors.length]}
            stroke="#334967"
            strokeWidth=".9"
          />
        ),
      });
    }
  }
  function link(a: V, b: V, w: number) {
    const p = project(a),
      q = project(b);
    const line = { x1: p.x, y1: p.y, x2: q.x, y2: q.y };
    layers.push({
      d: (p.d + q.d) / 2,
      node: (
        <g strokeLinecap="round">
          <line {...line} stroke="#15243e" strokeWidth={w + 4} />
          <line {...line} stroke="#54708d" strokeWidth={w} />
          <line
            {...line}
            stroke="#98b3cc"
            strokeWidth={w * 0.27}
            transform="translate(-1 -2)"
          />
        </g>
      ),
    });
  }
  const metal = ["#243850", "#d9e6f2", "#738faa", "#9cb7cd", "#53718c", "#42627d"];
  block([0, 0, 146], [195, 66, 47], metal);
  block([-12, 0, 174], [132, 48, 8], ["#28465b", "#53788c"]);
  block([109, 0, 147], [30, 57, 35], ["#10223b", "#295068"]);
  block([126, 0, 150], [5, 37, 8], ["#13cabe", "#96fff7"]);
  for (const side of [-1, 1])
    for (const front of [-1, 1]) {
      const base: V = [front * 79, side * 37, 143],
        hip: V = [front * 79, side * 55, 143];
      const knee: V = [front * 79 + 33, side * 55, 81],
        foot: V = [front * 79 - 8, side * 55, 6];
      const leg = (front > 0 ? "front" : "rear") + "_" + (side > 0 ? "left" : "right");
      link(base, hip, 24);
      link(hip, knee, 18);
      link(knee, foot, 11);
      const f = project(foot);
      layers.push({
        d: f.d,
        node: <ellipse cx={f.x} cy={f.y} rx="11" ry="7" fill="#17273b" />,
      });
      for (const [axis, point] of [
        ["hip", base],
        ["thigh", hip],
        ["knee", knee],
      ] as const) {
        const prefix = "joint_motor." + leg + "_";
        const calf = values.has(prefix + "calf");
        const name = prefix + (axis === "knee" && calf ? "calf"
          : axis === "thigh" && calf && !values.has(prefix + "thigh") ? "knee" : axis);
        const p = project(point);
        const t = values.get(name);
        const color =
          t == null
            ? "#687d92"
            : t >= threshold
              ? "#fb5169"
              : t >= threshold - 10
                ? "#fbb343"
                : "#24cfbc";
        layers.push({
          d: p.d + 3,
          node: (
            <circle
              cx={p.x}
              cy={p.y}
              r="12"
              stroke="#10223c"
              strokeWidth="3"
              fill="#425e7b"
            />
          ),
        });
        if (t == null) continue;
        marks.push({
          d: name === selected ? 1000 : p.d,
          node: (
            <g
              transform={`translate(${p.x},${p.y})`}
              role="button"
              tabIndex={0}
              aria-label={componentName(name) + " " + t + " °C"}
              onClick={() => onSelect(name)}
              onKeyDown={(e) => {
                if (e.key === "Enter" || e.key === " ") {
                  e.preventDefault();
                  onSelect(name);
                }
              }}
              onPointerDown={(e) => e.stopPropagation()}
              className="cursor-pointer"
            >
              <title>
                {componentName(name)} · {t} °C
              </title>
              {name === selected && (
                <circle r="14" stroke="#fff" fill="none" strokeWidth="2" />
              )}
              <circle
                r={name === selected ? 8 : 6}
                stroke="#13243e"
                fill={color}
                strokeWidth="2"
              />
            </g>
          ),
        });
      }
    }
  const ordered = (list: typeof layers) =>
    list.sort((a, b) => a.d - b.d).map((v, i) => <g key={i}>{v.node}</g>);
  return (
    <div
      className="rounded-xl text-white"
      style={{ background: "radial-gradient(ellipse at center,#27425b,#0a192c)" }}
    >
      <div className="flex items-center justify-between px-4 pt-3 text-xs">
        <span>关节温度 · 三维示意</span>
        <button type="button" onClick={() => rotate(32)}>
          复位视角
        </button>
      </div>
      <svg
        className="w-full cursor-grab touch-none"
        viewBox="0 0 440 295"
        aria-label="可旋转的机器狗关节图"
        onPointerDown={(e) => {
          drag.current = { x: e.clientX, yaw };
          e.currentTarget.setPointerCapture(e.pointerId);
        }}
        onPointerMove={(e) => {
          if (drag.current)
            rotate((drag.current.yaw + e.clientX - drag.current.x + 720) % 360);
        }}
        onLostPointerCapture={() => {
          drag.current = null;
        }}
      >
        <defs>
          <pattern id={id} width="36" height="18" patternUnits="userSpaceOnUse">
            <path
              d="M0 9L18 0L36 9L18 18Z"
              stroke="#6e98bb"
              opacity=".16"
              fill="none"
            />
          </pattern>
        </defs>
        <ellipse cx="220" cy="210" rx="207" ry="75" fill={`url(#${id})`} />
        <ellipse cx="220" cy="210" rx="123" ry="39" fill="#091426" opacity=".56" />
        {ordered(layers)}
        {ordered(marks)}
      </svg>
      <div className="flex items-center gap-3 px-4 pb-4 text-xs">
        <input
          aria-label="视角"
          type="range"
          min={0}
          max={360}
          className="w-1/3"
          value={yaw}
          onChange={(e) => rotate(+e.target.value)}
        />
        <span>拖动旋转 · 点击关节看证据</span>
      </div>
    </div>
  );
}
