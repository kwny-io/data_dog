"use client";

import Link from "next/link";
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { createScenario } from "@/lib/fault-scenario";
import { detail, get, link, post, stamp, type Device } from "@/lib/fleet";
import { Button } from "./ui/primitives";

const batch = 96;
const target = "joint_motor.front_left_knee";
type Check = { id: string; state: string; checks: { level: string; message: string }[] };

function prepare() {
  const serial = "SIM-GO2-" + Array.from(crypto.getRandomValues(new Uint32Array(2)),
    n => n.toString(16).padStart(8, "0")).join("");
  const profile = {
    serial, source: "simulation", channel: "file", firmware: "3.2.1",
    name: "Go2 演练 · " + serial.slice(-6), temperature: 95, current: 15, torque: 20,
    enabled: true, revision: 0,
  } as const;
  const id = "fleet.simulation." + serial;
  const device: Device = { ...profile, id, last_seen: 0, topic: "", owner: "" };
  const run = createScenario(device, {
    fullBody: true, mode: "friction", part: target, condition: "sim_walk",
    start: Date.now() - 120000, normalMinutes: 1, injectionMinutes: 1,
    seconds: 5, seed: 17, strength: 100,
  });
  const samples = run.rows.filter(r => r.part === target);
  return { id, profile, run, samples, events: run.rows.map(r => JSON.parse(r.raw)) };
}

function Metric({ label, unit, values }: { label: string; unit: string; values: number[] }) {
  const min = Math.min(...values);
  const max = Math.max(...values);
  const points = values.map((n, i) =>
    [i * 200 / (values.length - 1), 46 - 42 * (n - min) / (max - min || 1)].join(",")).join(" ");
  return (
    <div className="rounded-lg border border-rule p-3">
      <p className="flex flex-wrap justify-between gap-2">
        <span>{label}</span><strong>{values[0]} → {values.at(-1)} {unit}</strong>
      </p>
      <svg className="my-2 h-12 w-full text-teal-600 dark:text-teal-400"
        viewBox="0 0 200 50" preserveAspectRatio="none" aria-hidden="true">
        <path d="M100,0 V50" stroke="currentColor" strokeDasharray="3 3" opacity=".6" />
        <polyline points={points} fill="none" stroke="currentColor" strokeWidth="2" />
      </svg>
      <p className="flex justify-between text-xs text-ink-muted"><span>正常行走</span><span>摩擦增加</span></p>
    </div>
  );
}

export function SimulationSetup({ onSaved, back }: {
  onSaved: (id: string) => void;
  back: () => void;
}) {
  const [{ id, profile, run, samples, events }] = useState(prepare);
  const [registered, setRegistered] = useState(false);
  const [progress, setProgress] = useState({ done: 0, duplicates: 0 });
  const cache = useQueryClient();
  const check = useQuery({
    queryKey: ["fleet", "setup", "simulation", id],
    queryFn: () => post<Check>("/setup/check", profile),
    enabled: !registered, retry: false, refetchOnWindowFocus: false,
  });
  const ready = check.data?.id === id && check.data.state === "configured" &&
    !check.isFetching && !check.error;
  function verify(device?: Device) {
    if (device?.id !== id || device.source !== "simulation" || device.channel !== "file" ||
        device.serial !== profile.serial || device.firmware !== profile.firmware ||
        !device.enabled || device.revision !== 1) {
      throw new Error("设备身份或配置不匹配，已停止写入。请核对设备列表。");
    }
  }
  const write = useMutation({
    retry: false,
    mutationFn: async () => {
      if (!registered) {
        if (!ready) throw Error("请先完成编号和协议预检。");
        // Revision zero is a create-only request. A competing registration returns 409.
        const result = await post<{ items: Device[] }>("/devices", { devices: [profile] });
        verify(result.items[0]);
        setRegistered(true);
        void cache.invalidateQueries({ queryKey: ["fleet", "devices"] });
      }
      let { done, duplicates } = progress;
      while (done < events.length) {
        if (done || registered) {
          const current = await get<{ items: Device[] }>("/devices", {
            source: "simulation", device_id: id, limit: 1,
          });
          verify(current.items[0]);
        }
        const rows = events.slice(done, done + batch);
        const result = await post<{ accepted: number; duplicates: number }>(
          "/collect", { events: rows }, id,
        );
        if (result.accepted + result.duplicates !== rows.length)
          throw Error("服务器未确认整批样本，可按原事件编号重试。");
        done += rows.length;
        duplicates += result.duplicates;
        setProgress({ done, duplicates });
        if (done < events.length) await new Promise(resolve => setTimeout(resolve, 550));
      }
    },
    onSuccess: () => onSaved(id),
  });
  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-base font-semibold">Go2 仿真演练 · {write.isSuccess ? "已导入" : "样本预览"}</h2>
        <Button size="sm" disabled={write.isPending} onClick={back}>返回接入向导</Button>
      </div>
      <p className="break-all">{profile.name} · {id} · 仅仿真文件</p>
      <p>平地行走 2 分钟 · 12 个关节 · 每 5 秒一帧 · 共 {events.length} 条。第 2 分钟增加左前膝关节摩擦。</p>
      <div className="grid gap-3 md:grid-cols-3">
        <Metric label="温度" unit="°C" values={samples.map(r => r.value)} />
        <Metric label="电流" unit="A" values={samples.map(r => r.current!)} />
        <Metric label="扭矩" unit="N·m" values={samples.map(r => r.torque!)} />
      </div>
      <p className="text-xs text-ink-muted">
        {stamp(run.config.start / 1000)} 开始 · 虚线标记故障注入起点。仿真历史记录不会被判为真机在线。
      </p>
      {!registered && <>
        <p>当前仅预览。确认后将新建并启用独立仿真文件设备，保存历史样本，可能产生历史预警。</p>
        {check.isFetching ? <p role="status">正在核对设备编号和协议…</p> : ready ?
          <p className="text-teal-600">编号可用，协议检查通过。</p> :
          <div role="alert">
            {check.data?.checks.filter(c => c.level === "fail").map(c => c.message).join(" · ") ||
              "预检未通过，请检查服务连接。"}
            <Button size="sm" onClick={() => void check.refetch()}>重新预检</Button>
          </div>}
      </>}
      {registered && <div className="flex flex-wrap items-center gap-3">
        <p role="status">已确认 {progress.done} / {events.length} 条，含重复 {progress.duplicates} 条</p>
        <Link href={detail(id)} className={link}>查看仿真设备详情 →</Link>
      </div>}
      {write.error && <p role="alert">
        {write.error.message}
        {registered && " 已保留登记和成功批次。在本页重试可按原事件编号续传。"}
      </p>}
      {!write.isSuccess && <Button variant="primary" disabled={write.isPending || (!registered && !ready)}
        onClick={() => write.mutate()}>
        {write.isPending ? "正在登记或写入…" : registered ? "继续写入剩余仿真数据" :
          "确认新建并写入 " + events.length + " 条仿真数据"}
      </Button>}
    </>
  );
}
