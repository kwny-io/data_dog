"use client";

import Link from "next/link";
import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { card, detail, field, get, link, post, stamp, type Device } from "@/lib/fleet";
import { componentName } from "@/lib/vocabulary";
import { Button } from "./ui/primitives";
import { parseLog } from "./DeviceCheck";
import { SimulationSetup } from "./SimulationSetup";

type Suggestion = {
  serial: string;
  source: Device["source"] | "";
  kind: "dds" | "history";
  node: string;
  at: number;
};
const signalNames = { temperature: "温度", current: "电流", torque: "扭矩" };
type Coverage = {
  source: Device["source"];
  historical: boolean;
  covered: number;
  expected: number;
  missing: string[];
  missing_signals: Partial<Record<keyof typeof signalNames, string[]>>;
  complete: boolean;
};
type Report = {
  id: string;
  state: "configured" | "receiving" | "imported" | "waiting" | "issue";
  at: number;
  checks: { title: string; level: "pass" | "info" | "wait" | "fail"; message: string }[];
  samples: { component: string; time: number; temperature: number }[];
  coverage?: Coverage | null;
};
const channels = {
  dds: "Go2 SDK · DDS 只读",
  mqtt: "MQTT 订阅",
  http: "HTTP 上报",
  file: "导入 JSONL 文件",
};
const states = {
  configured: "配置预检通过 · 尚未验证连接",
  receiving: "近期收到有效遥测",
  imported: "已导入历史样本",
  waiting: "等待接入条件",
  issue: "需要处理",
};
const levels = { pass: "通过", wait: "待确认", info: "提示", fail: "异常" };

function JointCoverage({ data }: { data: Coverage }) {
  return (
    <div className="space-y-2 rounded-lg border border-rule bg-paper p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <strong>关节覆盖 {data.covered} / {data.expected}</strong>
        <span className={data.complete ? "text-ink-muted" : "text-amber-600"}>
          {data.complete ? "窗口内已采齐配置指标" : "采样不完整"}
        </span>
      </div>
      <p className="text-xs text-ink-muted">
        {data.source === "live" ? "真机" : "仿真"} ·{" "}
        {data.historical ? "当前配置的文件样本，不代表实时在线" : "近 60 秒内有效采样，不含补传"}。
        仅统计窗口内是否有读数，不代表持续在线或设备健康。
      </p>
      {data.missing.length > 0 && (
        <p>缺失关节 · {data.missing.map(componentName).join("、")}</p>
      )}
      {(Object.keys(signalNames) as (keyof typeof signalNames)[]).map(name => {
        const parts = data.missing_signals[name];
        if (!parts?.length) return null;
        return (
          <p key={name}>
            {signalNames[name]}缺测 · {parts.length === data.covered
              ? "全部已覆盖关节" : parts.map(componentName).join("、")}
          </p>
        );
      })}
    </div>
  );
}

function ReportView({ report }: { report: Report }) {
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <strong>{states[report.state]}</strong>
        <span className="text-ink-muted text-xs">检查于 {stamp(report.at)}</span>
      </div>
      {report.coverage && <JointCoverage data={report.coverage} />}
      <ul className="space-y-2">
        {report.checks.map((c) => (
          <li key={c.title} className="flex flex-wrap gap-2">
            <span className={
              c.level === "pass" ? "text-teal-600" : c.level === "fail" ? "text-red-500" :
              c.level === "wait" ? "text-amber-600" : "text-ink-muted"
            }>
              {levels[c.level]} · {c.title}
            </span>
            <span className="min-w-32 flex-1 break-words">{c.message}</span>
          </li>
        ))}
      </ul>
      {report.samples.length > 0 && (
        <details>
          <summary className="cursor-pointer">
            当前配置下的最近样本 · {report.samples.length} 个部件（可能包含过期读数）
          </summary>
          <div className="mt-2 grid gap-2 md:grid-cols-2">
            {report.samples.map((s) => (
              <div className="border-rule rounded border p-2" key={s.component}>
                <p>{componentName(s.component)} · {s.temperature} °C</p>
                <p className="text-ink-muted text-xs">{stamp(s.time)}</p>
              </div>
            ))}
          </div>
        </details>
      )}
    </div>
  );
}

export function ConnectionStatus({ id, close }: { id: string; close: () => void }) {
  const status = useQuery({
    queryKey: ["fleet", "connection", id],
    queryFn: () => get<Report>("/devices/" + encodeURIComponent(id) + "/connection"),
    refetchInterval: 5000,
    retry: false,
  });
  return (
    <section className={card}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="break-all font-semibold">连接自检 · {id}</h2>
        <div className="flex items-center gap-3">
          <Link className={link} href={detail(id)}>设备详情与导入 →</Link>
          <Button size="sm" onClick={() => void status.refetch()} disabled={status.isFetching}>
            重新检查
          </Button>
          <Button size="sm" onClick={close}>收起</Button>
        </div>
      </div>
      {status.error ? <p role="alert">{status.error.message}</p> :
        status.data ? <ReportView report={status.data} /> : <p>正在读取心跳和采样…</p>}
      <p className="text-ink-muted text-xs">
        每 5 秒更新。按最近 180 条中的采样时间和入库时间判断，补传与旧配置不作为在线依据。
      </p>
    </section>
  );
}

type Draft = Pick<Device, "serial" | "name" | "source" | "channel" | "topic" | "firmware">
  & { dds_condition: string };
const empty: Draft = {
  serial: "", name: "", source: "simulation", channel: "file", topic: "", firmware: "3.2.1",
  dds_condition: "",
};
const validId = /^[a-zA-Z0-9_.-]{1,60}$/;

function FilePreview({ serial, firmware, fill }: {
  serial: string;
  firmware: string;
  fill: (fields: Partial<Draft>) => void;
}) {
  const inspect = useMutation({
    mutationFn: async (file: File) => {
      if (file.size > 20 * 1024 * 1024) throw Error("文件超过 20 MiB，请拆分后再预览。");
      const rows = parseLog(await file.text(), 20);
      const first = rows[0]!;
      if (!validId.test(first.device) ||
          rows.some((r) => r.device !== first.device || r.firmware !== first.firmware))
        throw Error("请确认每行有相同的有效 device_sn 和固件版本。");
      return { count: rows.length, first };
    },
  });
  const sample = inspect.data?.first;
  return (
    <div className="space-y-2">
      <label className="block">
        可选 · 本地读取前 20 条，不上传或导入
        <input className={field} type="file" accept=".jsonl,.ndjson,.txt" disabled={inspect.isPending}
          onChange={(e) => {
            const file = e.target.files?.[0];
            e.target.value = "";
            if (file) inspect.mutate(file);
          }} />
      </label>
      {inspect.error && <p role="alert">{inspect.error.message}</p>}
      {sample && (
        <p>
          {inspect.data?.count} 条 · {sample.device} · 固件 {sample.firmware} · 首条
          {" "}{componentName(sample.part)} {sample.value} °C{" "}
          {(sample.device !== serial || sample.firmware !== firmware) && (
            <button type="button" className={link}
              onClick={() => fill({ serial: sample.device, firmware: sample.firmware })}>
              使用文件中的编号和固件
            </button>
          )}
        </p>
      )}
    </div>
  );
}

export function ConnectionWizard({ onSaved }: { onSaved: (id: string) => void }) {
  const [practice, setPractice] = useState(false);
  const [draft, update] = useState<Draft>(empty);
  const [review, showReview] = useState(false);
  const [enabled, enable] = useState(false);
  const [confirmed, confirm] = useState(false);
  const [error, setError] = useState("");
  const sources = useQuery({
    queryKey: ["fleet", "setup", "sources"],
    queryFn: () => get<{ items: Suggestion[] }>("/setup/sources"),
    enabled: !practice,
    refetchInterval: 30000,
    retry: false,
  });
  const spec = {
    ...draft,
    serial: draft.serial.trim(),
    name: draft.name.trim(),
    firmware: draft.firmware.trim(),
    topic: draft.channel === "mqtt" ? draft.topic.trim() : "",
    dds_condition: draft.channel === "dds" ? draft.dds_condition.trim() : "",
  };
  const key = "fleet." + spec.source + "." + spec.serial;
  const preflight = useQuery({
    queryKey: ["fleet", "preflight", spec],
    queryFn: () => post<Report>("/setup/check", spec),
    enabled: review,
    retry: false,
    refetchOnWindowFocus: false,
  });
  const save = useMutation({
    mutationFn: () => post<{ items: Device[] }>("/devices", { devices: [{ ...spec, enabled }] }),
    onSuccess: (response) => {
      update(empty);
      showReview(false);
      enable(false);
      confirm(false);
      onSaved(response.items[0]!.id);
    },
  });
  function fill(change: Partial<Draft>) {
    setError("");
    update((current) => ({ ...current, ...change }));
  }
  function choose(s: Suggestion) {
    setError("");
    update({ ...empty, serial: s.serial, channel: s.kind === "dds" ? "dds" : "file",
      source: s.source || "simulation" });
  }
  function next() {
    if (!validId.test(spec.serial)) return setError("请输入 1 至 60 位英文、数字、点、短横线或下划线。");
    if (!/^3\.[1-9]\d*(\.\d+)?$/.test(spec.firmware)) return setError("请核对 Go2 固件版本，当前支持 3.1 至 4.0 之前的版本。");
    if (spec.channel === "mqtt" && !/^[a-zA-Z0-9_./-]{1,140}$/.test(spec.topic))
      return setError("请填写具体的订阅主题，不能使用通配符。");
    showReview(true);
  }
  const live = draft.source === "live";
  if (practice) return <section className={card}>
    <SimulationSetup onSaved={onSaved} back={() => setPractice(false)} />
  </section>;
  return (
    <section className={card}>
      {!review && !live && (
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-rule pb-3">
          <div>
            <strong>还没有真机？先试用 Go2 仿真</strong>
            <p className="text-xs text-ink-muted">本地预览整机行走与故障样本，确认后才登记新设备。</p>
          </div>
          <Button onClick={() => setPractice(true)}>一键准备仿真演练</Button>
        </div>
      )}
      <h2 className="text-base font-semibold">
        {review ? "第 2 步 · 检查配置并登记" : "第 1 步 · 选择设备与数据源"}
      </h2>
      {!review ? (
        <>
          <div className="flex flex-wrap items-center gap-3">
            <strong>Unitree Go2 · motor-log-v2</strong>
            <Button size="sm" disabled={sources.isFetching} onClick={() => void sources.refetch()}>
              刷新可用来源
            </Button>
          </div>
          <p className="text-ink-muted">
            自动查找本租户在线节点绑定的 DDS 编号和近期上报的旧编号。未扫描局域网，选择编号后仍需核对来源。
          </p>
          {sources.error && <p role="alert">{sources.error.message}</p>}
          {sources.data?.items.length === 0 && <p>未发现新来源，可手动填写编号。</p>}
          <div className="flex max-h-40 flex-wrap gap-2 overflow-y-auto">
            {sources.data?.items.map((s) => (
              <Button key={s.kind + s.source + s.serial} onClick={() => choose(s)} size="sm">
                {s.serial} · {s.kind === "dds" ? "DDS 绑定 · " + (s.source === "live" ? "真机" : "仿真") : "旧记录 · 来源待确认"}
              </Button>
            ))}
          </div>
          <div className="grid gap-3 md:grid-cols-2">
            <label>数据来源
              <select className={field} value={draft.source}
                onChange={(e) => fill({ source: e.target.value as Draft["source"] })}>
                <option value="simulation">仿真</option>
                <option value="live">真机</option>
              </select>
            </label>
            <label>采集方式
              <select className={field} value={draft.channel}
                onChange={(e) => fill({ channel: e.target.value as Draft["channel"] })}>
                {Object.entries(channels).map(([id, name]) => <option key={id} value={id}>{name}</option>)}
              </select>
            </label>
            <label>单台设备编号
              <input className={field} maxLength={60} placeholder="例如 GO2-01" value={draft.serial}
                onChange={(e) => fill({ serial: e.target.value })} />
            </label>
            <label>实际固件版本
              <input className={field} maxLength={40} value={draft.firmware}
                onChange={(e) => fill({ firmware: e.target.value })} />
            </label>
            <label>设备别名（选填）
              <input className={field} maxLength={80} value={draft.name}
                onChange={(e) => fill({ name: e.target.value })} />
            </label>
            {draft.channel === "dds" && (
              <label>固定工况（选填）
                <input className={field} maxLength={40} value={draft.dds_condition}
                  placeholder="工况变化或未知时留空"
                  onChange={e => fill({ dds_condition: e.target.value })} />
                <span className="text-xs text-ink-muted">同一配置期间所有 DDS 采样将沿用此标签。</span>
              </label>
            )}
            {draft.channel === "mqtt" && (
              <label>完整 MQTT 主题
                <input className={field} maxLength={140} value={draft.topic}
                  placeholder="site-a/go2/GO2-01/motor" onChange={(e) => fill({ topic: e.target.value })} />
              </label>
            )}
          </div>
          {draft.channel === "file" ? (
            <FilePreview serial={spec.serial} firmware={spec.firmware} fill={fill} />
          ) : (
            <p className="break-all">
              {draft.channel === "dds" ? "请在目标设备网络的采集节点设置 DD_FLEET_DDS_DEVICE=" + key :
                draft.channel === "mqtt" ? "节点需预先配置代理和租户主题前缀，每台设备单独订阅。" :
                "上报端需使用设备标识 " + key + " 和对应租户的认证头。"}
            </p>
          )}
          {error && <p role="alert">{error}</p>}
          <Button variant="primary" onClick={next}>下一步 · 检查接入条件</Button>
        </>
      ) : (
        <>
          <p className="break-all">
            {live ? "真机" : "仿真"} · {key} · {channels[spec.channel]} · {spec.firmware} {spec.topic}
            {spec.dds_condition && " · 固定工况 " + spec.dds_condition}
          </p>
          {preflight.isFetching ? <p>正在核对配置…</p> : preflight.error ?
            <p role="alert">{preflight.error.message}</p> :
            preflight.data && <ReportView report={preflight.data} />}
          <p className="text-ink-muted">
            默认温度阈值 95 °C 仅供演示，可在设备列表编辑阈值。保存后会打开连接自检。
          </p>
          <div className="flex flex-wrap items-center gap-4">
            <label><input type="checkbox" checked={enabled} onChange={(e) => enable(e.target.checked)} /> 保存时启用采集</label>
            {live && <label><input type="checkbox" checked={confirmed} onChange={(e) => confirm(e.target.checked)} /> 已核对真机编号和数据来源</label>}
          </div>
          <div className="flex flex-wrap gap-3">
            <Button disabled={save.isPending} onClick={() => {
              showReview(false);
              enable(false);
              confirm(false);
              save.reset();
            }}>返回修改</Button>
            <Button disabled={preflight.isFetching || save.isPending} onClick={() => void preflight.refetch()}>
              重新预检
            </Button>
            <Button variant="primary" disabled={save.isPending || preflight.isFetching ||
              !preflight.data || !!preflight.error || (live && !confirmed) ||
              (enabled && preflight.data.state === "issue")}
              onClick={() => save.mutate()}>
              {enabled ? "确认登记并启用" : "仅登记，暂不采集"}
            </Button>
          </div>
          {save.error && <p role="alert">{save.error.message}</p>}
        </>
      )}
    </section>
  );
}
