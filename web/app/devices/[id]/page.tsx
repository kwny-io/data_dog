"use client";
import { PageHeading } from "@/components/Workspace";
import { ConsoleIcon } from "@/components/ConsoleIcon";
import { useParams, useSearchParams } from "next/navigation";
import Link from "next/link";
import { Suspense, useMemo, useState } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/primitives";
import { DeviceStudio } from "@/components/DeviceStudio";
import { LiveMonitor } from "@/components/LiveMonitor";
import { LiveTrends } from "@/components/LiveTrends";
import { DeviceLifecycle } from "@/components/DeviceLifecycle";
import { ReplayLabel } from "@/components/IntervalEvaluation";
import { Prognostics } from "@/components/Prognostics";
import { FleetBenchmarks } from "@/components/FleetBenchmarks";
import { FaultScenario } from "@/components/FaultScenario";
import { toSamples, useLiveFrames } from "@/lib/fleet-live";
import { parseLog } from "@/components/DeviceCheck";
import { exampleRun, type Sample } from "@/lib/telemetry-replay";
import { componentName } from "@/lib/vocabulary";
import {
  get,
  post,
  card,
  field,
  link,
  stamp,
  environment,
  type Device,
  type History,
  type Life,
  type Health,
  type FleetWarning,
} from "@/lib/fleet";

function Connection({ d }: { d: Device }) {
  const [rows, set] = useState<Sample[]>([]);
  const [error, fail] = useState("");
  const [progress, update] = useState("");
  const cache = useQueryClient();
  const upload = useMutation({
    mutationFn: async () => {
      if (
        rows.some(
          (r) =>
            r.firmware !== d.firmware || (r.device !== d.serial && r.device !== d.id),
        )
      )
        throw Error("编号或固件与配置不匹配，请核对每条记录的 device_sn 和 firmware。");
      let accepted = 0,
        duplicates = 0;
      for (let i = 0; i < rows.length; i += 100) {
        const events = rows.slice(i, i + 100).map((r) => JSON.parse(r.raw));
        const result = await post<{ accepted: number; duplicates: number }>(
          "/collect",
          { events },
          d.id,
        );
        accepted += result.accepted;
        duplicates += result.duplicates;
        update(
          "已写入 " +
            accepted +
            " · 已忽略重复 " +
            duplicates +
            " · 共 " +
            rows.length +
            " 条",
        );
        if (i + 100 < rows.length) await new Promise((r) => setTimeout(r, 550));
      }
    },
    onSettled: () => void cache.invalidateQueries({ queryKey: ["fleet"] }),
    onSuccess: () => set([]),
  });
  return (
    <div className={card}>
      <strong>
        {d.channel.toUpperCase()} · {d.enabled ? "已启用" : "已暂停"} · 固件{" "}
        {d.firmware}
      </strong>
      <p>
        最近接收 · {stamp(d.last_seen)} {d.owner && " · 采集节点 " + d.owner}
      </p>
      {d.channel === "mqtt" || d.channel === "dds" ? (
        <p className="break-all">
          {d.channel === "mqtt"
            ? "主题 " + d.topic
            : "DDS · rt/lowstate · DD_FLEET_DDS_DEVICE=" + d.id}{" "}
          ·{" "}
          {d.owner
            ? "已由节点接管，仍需确认采样时间。"
            : "等待匹配的采集节点，请核对节点环境和启用状态。"}
        </p>
      ) : d.channel === "http" ? (
        <p className="break-all">
          向后端 POST /v1/fleet/collect，带租户和认证头，X-Device-Sn 为 {d.id}。正文为{" "}
          {'{"events":[…]}'}，每条为 motor-log-v2，单批最多 400 条。
        </p>
      ) : (
        <>
          <p>
            选择 JSONL 后先预览，再确认写入。单次最多 12,000 条、20
            MiB。中断后可重传，同编号事件会跳过。
          </p>
          <div className="flex flex-wrap items-center gap-3">
            <input
              aria-label="选择设备日志"
              type="file"
              accept=".jsonl,.ndjson,.txt"
              disabled={upload.isPending}
              className="max-w-full"
              onChange={async (e) => {
                const file = e.target.files?.[0];
                e.target.value = "";
                if (!file) return;
                set([]);
                fail("");
                update("");
                upload.reset();
                try {
                  if (file.size > 20 * 1024 * 1024) throw Error("文件超过 20 MiB");
                  const batch = parseLog(await file.text(), 12001);
                  if (batch.length > 12000) throw Error("超过 12,000 条，请分段导入");
                  set(batch);
                } catch (ex) {
                  fail(String(ex));
                }
              }}
            />
            {d.source === "simulation" && (
              <Button
                disabled={upload.isPending}
                onClick={() => {
                  fail("");
                  update("");
                  upload.reset();
                  set(
                    exampleRun().map((r) => ({
                      ...r,
                      device: d.serial,
                      raw: JSON.stringify({
                        ...JSON.parse(r.raw),
                        device_sn: d.serial,
                      }),
                    })),
                  );
                }}
              >
                预览仿真样例
              </Button>
            )}
          </div>
          {d.source === "simulation" && (
            <fieldset disabled={upload.isPending}>
              <FaultScenario device={d} preview={items => {
                upload.reset();
                fail("");
                update("");
                set(items);
              }} />
            </fieldset>
          )}
          {rows[0] && (
            <div className="space-y-2">
              <p>
                {rows.length} 条 · 首条 {rows[0].device || "缺少编号"} ·{" "}
                {rows[0].firmware} · {componentName(rows[0].part)} · {rows[0].value} °C
              </p>
              <Button
                variant="primary"
                disabled={upload.isPending || !d.enabled}
                onClick={() => upload.mutate()}
              >
                确认写入{environment(d)}设备
              </Button>
            </div>
          )}
          <p role="status">{progress}</p>
          {(error || upload.error) && (
            <p role="alert">{error || upload.error?.message}</p>
          )}
        </>
      )}
    </div>
  );
}
function Maintenance({ d, health }: { d: Device; health: Health[] }) {
  const [component, pick] = useState("");
  const [age, input] = useState("");
  const part =
    health.find((h) => h.component === component)?.component ??
    health[0]?.component ??
    "";
  const cache = useQueryClient();
  const plan = useMutation({
    mutationFn: () => post<{ items: unknown[] }>("/devices/" + d.id + "/plan", {}),
    onSuccess: () => {
      void cache.invalidateQueries({ queryKey: ["fleet", "orders"] });
      void cache.invalidateQueries({ queryKey: ["fleet", "overview"] });
    },
  });
  const life = useQuery({
    queryKey: ["fleet", "life", d.id, part, age],
    queryFn: () =>
      get<Life>("/devices/" + d.id + "/lifetime", { component: part, age }),
    enabled: !!part && !!age && +age >= 0,
  });
  const result = life.data;
  const names: Record<string, string> = {
    temperature: "温度 °C",
    current: "电流 A",
    torque: "扭矩 N·m",
  };
  return (
    <section className={card}>
      <h2 className="font-semibold">
        最新健康评估 · 近 1,800 条 · 趋势预警范围 24 小时
      </h2>
      <p className="text-ink-muted">
        仅评估有读数且设定阈值的指标。按最后采样时刻评估，历史筛选和回放阈值不会更改下方计划。
      </p>
      <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
        {health.map((h) => (
          <div key={h.component} className="border-rule rounded-lg border p-3">
            <div className="flex justify-between gap-2">
              <strong>{componentName(h.component)}</strong>
              <span
                className={
                  h.level === "urgent"
                    ? "text-red-500"
                    : h.level === "watch"
                      ? "text-amber-600"
                      : "text-teal-600"
                }
              >
                {h.score} 分 ·{" "}
                {{ urgent: "优先复核", watch: "24 小时内", normal: "未预警" }[h.level]}
              </span>
            </div>
            {Object.entries(h.metrics).map(([k, m]) => (
              <p key={k}>
                {names[k]} · {m.value.toFixed(2)} / {m.limit}{" "}
                {m.over
                  ? "已越线"
                  : m.eta_h != null
                    ? "预计 " + m.eta_h.toFixed(2) + " h 后越线"
                    : ""}
              </p>
            ))}
            {h.combined && <b>多指标同时预警</b>}
            {h.plan.map((p) => (
              <p key={p}>{p}</p>
            ))}
          </div>
        ))}
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <Button
          disabled={plan.isPending || !health.some((h) => h.plan.length)}
          onClick={() => plan.mutate()}
        >
          按最新预警生成维修工单
        </Button>
        <Link
          className={link}
          href={{ pathname: "/maintenance", query: { device: d.id } }}
        >
          查看本机工单 →
        </Link>
        {plan.data && "关联 " + plan.data.items.length + " 个工单，已有待办自动复用"}
        {plan.error?.message}
      </div>
      <h3 className="font-semibold">历史工单失效回顾 · {environment(d)}样本</h3>
      <div className="grid gap-3 md:grid-cols-2">
        <select
          className={field}
          aria-label="寿命评估部件"
          value={part}
          onChange={(e) => pick(e.target.value)}
        >
          {health.map((h) => (
            <option key={h.component} value={h.component}>
              {componentName(h.component)}
            </option>
          ))}
        </select>
        <input
          className={field}
          type="number"
          min="0"
          placeholder="本部件已运行小时数"
          value={age}
          onChange={(e) => input(e.target.value)}
        />
      </div>
      <p>按同环境同部件的已复检失效记录估算，未计入尚未失效的部件。仅用于回顾分析。</p>
      {life.error?.message}
      {result && (
        <p>
          符合条件 {result.eligible} / {result.cycles} 条 ·{" "}
          {result.median_h == null
            ? "至少需要 " + result.minimum + " 条超过当前运行时长的记录"
            : "剩余中位数 " +
              result.median_h +
              " h · P10–P90 为 " +
              result.p10_h +
              "–" +
              result.p90_h +
              " h · 历史回测 " +
              result.validation_count +
              " 次 · 平均绝对误差 " +
              (result.mae_h == null ? "待积累样本" : result.mae_h + " h")}
        </p>
      )}
    </section>
  );
}
export default function DevicePage() {
  return <Suspense fallback="正在读取设备…"><DeviceRoute /></Suspense>;
}

type Focus = Pick<FleetWarning, "component" | "start">;

function warningWindow(w: Focus): Record<string, string> {
  return {
    start: new Date((Math.floor(w.start) - 30) * 1000).toISOString(),
    end: new Date((Math.ceil(w.start) + 30) * 1000).toISOString(),
    component: w.component,
  };
}

function DeviceRoute() {
  const id = decodeURIComponent(useParams<{ id: string }>().id);
  const query = useSearchParams();
  const start = Number(query.get("at"));
  const component = query.get("component") ?? "";
  const initial = component && component.length <= 120 && start > 0 && start < 253402300769
    ? { start, component } : undefined;
  return <DeviceSession key={JSON.stringify([id, initial])} id={id} initial={initial} />;
}

function localTime(iso?: string) {
  if (!iso) return "";
  const date = new Date(iso);
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000)
    .toISOString()
    .slice(0, 23);
}

function DeviceSession({ id, initial }: { id: string; initial?: Focus }) {
  const [mode, switchTo] = useState<"live" | "history" | undefined>(initial ? "history" : undefined);
  const [focus, setFocus] = useState<Focus | undefined>(initial);
  const [revision, resetPage] = useState(0);
  const [filters, apply] = useState<Record<string, string>>(() => initial ? warningWindow(initial) : {});
  const [before, seek] = useState("");
  const data = useQuery({
    queryKey: ["fleet", "history", id, filters, before, revision],
    queryFn: () =>
      get<History>("/devices/" + encodeURIComponent(id) + "/history", {
        legacy: "true",
        before,
        ...filters,
      }),
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    gcTime: 0,
    retry: false,
  });
  const info = data.data;
  const available = !!info?.device?.enabled && info.device.channel !== "file";
  const live = available && mode !== "history";
  const stream = useLiveFrames(id, live);
  const current = live ? stream.snapshot ?? info : info;
  const d = current?.device;
  const monitor = current?.monitor;
  const online = live && !!d?.enabled && d.channel !== "file" &&
    stream.transport === "stream" && !!monitor?.quality.fresh && !monitor.quality.replayed;
  const samples = useMemo(
    () => toSamples(info?.items ?? [], id, info?.device?.firmware ?? ""),
    [info, id],
  );

  function showHistory(criteria: Record<string, string>, warning?: FleetWarning) {
    switchTo("history");
    setFocus(warning);
    apply(criteria);
    seek("");
    resetPage((n) => n + 1);
  }

  function replayAlert(warning: FleetWarning) {
    showHistory(warningWindow(warning), warning);
  }
  return (
    <div className="dd-overview">
      <PageHeading icon="device" title={d ? environment(d) + " · " + (d.name || d.serial) : id}>
        <Link className="dd-secondary" href="/devices"><ConsoleIcon name="device" />设备管理</Link>
        <button type="button" className="dd-primary" onClick={() => void data.refetch()}>
          <ConsoleIcon name="refresh" />刷新快照与配置
        </button>
      </PageHeading>
      {d && <Connection key={d.id + d.revision} d={d} />}
      {d && (
        <div className="flex flex-wrap items-center gap-3 text-sm">
          <Button
            variant={live ? "primary" : "secondary"}
            aria-pressed={live}
            disabled={!available}
            onClick={() => switchTo("live")}
          >跟随采集</Button>
          <Button
            aria-pressed={!live}
            variant={!live ? "primary" : "secondary"}
            onClick={() => switchTo("history")}
          >历史回放</Button>
          <span role="status" className={online ? link : "text-ink-muted"}>
            {live
              ? !d.enabled || d.channel === "file" ? "采集已暂停或来源已切换，请刷新配置"
                : {
                    connecting: "正在订阅采集数据…",
                    stream: online ? "实时同步 · SSE" : "推送已连接 · 等待新鲜采样",
                    polling: "推送不可用 · 已切换为每 3 秒轮询",
                    offline: "未收到推送 · 正在重试，保留上次读数",
                  }[stream.transport]
              : d.channel === "file" ? "文件来源 · 仅历史回放"
                : !d.enabled ? "采集已暂停 · 仅历史回放" : "历史快照 · 切换视图会保留本页回放位置"}
          </span>
        </div>
      )}
      {monitor && (
        <LiveMonitor
          monitor={monitor}
          frozen={!live || !d?.enabled || !stream.snapshot || stream.transport === "offline"}
          onReplay={replayAlert}
        />
      )}
      {live && d && (
        stream.rows.length ? (
          <DeviceStudio
            key={"stream-" + d.id + d.revision}
            archive={{
              live: true,
              smooth: online,
              rows: stream.rows,
              label: environment(d) + " · " + d.serial + (online ? " · 实时" : " · 最近读数"),
              temperature: d.temperature,
              current: d.current,
              torque: d.torque,
            }}
          />
        ) : <p className={card}>等待首批可显示的温度和关节采样。可切换到历史回放查看已有数据。</p>
      )}
      <div hidden={live} className="space-y-5">
        <form
          key={revision}
          className={card}
          onSubmit={(e) => {
            e.preventDefault();
            const fields = new FormData(e.currentTarget);
            const iso = (key: string) =>
              fields.get(key) ? new Date(String(fields.get(key))).toISOString() : "";
            showHistory({
              start: iso("start"),
              end: iso("end"),
              component: String(fields.get("component")).trim(),
            });
          }}
        >
          <strong>历史回放 · 每页最多 1,200 条</strong>
          <div className="grid items-end gap-2 md:grid-cols-4">
            <label>
              起始时间
              <input className={field} type="datetime-local" step="0.001" defaultValue={localTime(filters.start)} name="start" />
            </label>
            <label>
              结束时间
              <input className={field} type="datetime-local" step="0.001" defaultValue={localTime(filters.end)} name="end" />
            </label>
            <label>
              部件编号
              <input className={field} list="parts" name="component" defaultValue={filters.component} placeholder="全部" />
              <datalist id="parts">
                {info?.health.map((h) => (
                  <option key={h.component} value={h.component}>
                    {componentName(h.component)}
                  </option>
                ))}
              </datalist>
            </label>
            <Button type="submit">筛选记录</Button>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <button
              className={link}
              type="reset"
              onClick={() => showHistory({})}
            >
              返回最新
            </button>
            {info?.before && (
              <button className={link} type="button" onClick={() => { setFocus(undefined); seek(info.before!); }}>
                更早记录 →
              </button>
            )}
            {data.isLoading
              ? "读取中…"
              : (data.error?.message ??
                "可回放 " +
                  samples.length +
                  " / " +
                  info?.items.length +
                  " 条 · 需要时间和温度")}
          </div>
          {focus && <p>定位时间 · {componentName(focus.component)} · {stamp(focus.start)}
            {!!samples.length && " · 已定位至就近采样"}</p>}
        </form>
        {!live && d && !!info?.items.length && (
          <ReplayLabel key={id + "/" + revision + "/" + before} device={d} points={info.items} />
        )}
        {!!samples.length && (mode != null || !available) && (
          <DeviceStudio
            key={id + before + revision + info?.device?.revision}
            suspended={live}
            archive={{
              rows: samples,
              focus: focus == null ? undefined : focus.start * 1000,
              label: info?.device ? environment(info.device) + " · " + info.device.serial : "原始来源未分类 · " + id,
              temperature: info?.device?.temperature ?? 95,
              current: info?.device?.current,
              torque: info?.device?.torque,
            }}
          />
        )}
      </div>
      {d && (
        <LiveTrends
          device={d}
          follow={live}
          onReplay={(start, end) => showHistory({
            start: new Date(start * 1000).toISOString(),
            end: new Date(end * 1000 - 1).toISOString(),
          })}
        />
      )}
      {d && current && !!current.health.length && <Maintenance d={d} health={current.health} />}
      {d && <DeviceLifecycle key={"asset-" + d.id} device={d} />}
      {d && <Prognostics key={"rul-" + d.id} device={d} />}
      {d && <FleetBenchmarks device={d} />}
    </div>
  );
}
