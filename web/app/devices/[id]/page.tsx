"use client";
import { useParams } from "next/navigation";
import Link from "next/link";
import { useMemo, useState } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/primitives";
import { DeviceStudio } from "@/components/DeviceStudio";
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
    onSuccess: () => void cache.invalidateQueries({ queryKey: ["fleet"] }),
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
      <h3 className="font-semibold">剩余寿命估算 · {environment(d)}样本</h3>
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
  const id = decodeURIComponent(useParams<{ id: string }>().id);
  const [filters, apply] = useState<Record<string, string>>({});
  const [before, seek] = useState("");
  const data = useQuery({
    queryKey: ["fleet", "history", id, filters, before],
    queryFn: () =>
      get<History>("/devices/" + encodeURIComponent(id) + "/history", {
        legacy: "true",
        before,
        ...filters,
      }),
    refetchInterval: before || filters.end ? false : 15000,
    retry: false,
  });
  const info = data.data,
    d = info?.device;
  const samples = useMemo<Sample[]>(
    () =>
      info?.items
        .filter(
          (r) =>
            Number.isFinite(r.metrics?.temperature) &&
            Number.isFinite(Date.parse(r.occurred_at)),
        )
        .map((r) => ({
          ...r.metrics,
          id: r.event_id,
          device: id,
          part: r.component_ref,
          time: Date.parse(r.occurred_at),
          value: r.metrics.temperature!,
          firmware: d?.firmware ?? "",
          raw: "",
        }))
        .sort((a, b) => a.time - b.time) ?? [],
    [info, d, id],
  );
  return (
    <div className="space-y-5">
      <Link className={link} href="/devices">
        ← 设备管理
      </Link>
      <h1 className="text-2xl font-semibold break-all">
        {d ? environment(d) + " · " + (d.name || d.serial) : id}
      </h1>
      {d && <Connection key={d.id + d.revision} d={d} />}
      <form
        className={card}
        onSubmit={(e) => {
          e.preventDefault();
          const fields = new FormData(e.currentTarget);
          const iso = (key: string) =>
            fields.get(key) ? new Date(String(fields.get(key))).toISOString() : "";
          apply({
            start: iso("start"),
            end: iso("end"),
            component: String(fields.get("component")).trim(),
          });
          seek("");
        }}
      >
        <strong>历史回放 · 每页最多 1,200 条</strong>
        <div className="grid items-end gap-2 md:grid-cols-4">
          <label>
            起始时间
            <input className={field} type="datetime-local" name="start" />
          </label>
          <label>
            结束时间
            <input className={field} type="datetime-local" name="end" />
          </label>
          <label>
            部件编号
            <input className={field} list="parts" name="component" placeholder="全部" />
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
            onClick={() => {
              apply({});
              seek("");
            }}
          >
            返回最新
          </button>
          {info?.before && (
            <button className={link} type="button" onClick={() => seek(info.before!)}>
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
      </form>
      {!!samples.length && (
        <DeviceStudio
          key={id + before + JSON.stringify(filters) + d?.revision}
          archive={{
            rows: samples,
            label: d ? environment(d) + " · " + d.serial : "原始来源未分类 · " + id,
            temperature: d?.temperature ?? 95,
            current: d?.current,
            torque: d?.torque,
          }}
        />
      )}
      {d && info && !!info.health.length && <Maintenance d={d} health={info.health} />}
    </div>
  );
}
