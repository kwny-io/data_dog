"use client";
import Link from "next/link";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Button } from "@/components/ui/primitives";
import {
  get,
  post,
  stamp,
  card,
  field,
  link,
  detail,
  environment,
  type Page,
  type Device,
  type NodeInfo,
} from "@/lib/fleet";
function Setup({
  device,
  serial,
  onSaved,
}: {
  device?: Device;
  serial: string;
  onSaved: () => void;
}) {
  const [channel, setChannel] = useState(device?.channel ?? "file");
  const [source, setSource] = useState(device?.source ?? "simulation");
  const cache = useQueryClient();
  const save = useMutation({
    mutationFn: (data: FormData) => {
      const val = (k: string) => String(data.get(k) ?? "").trim();
      const ids = val("ids")
        .split(/[，,\s]+/)
        .filter(Boolean);
      if (
        !ids.length ||
        ids.length > 100 ||
        new Set(ids).size !== ids.length ||
        ids.some((id) => !/^[a-zA-Z0-9_.-]{1,60}$/.test(id))
      )
        throw Error("请输入 1 至 100 个不同的编号，只用英文、数字、点、下划线或短横线");
      if (source === "live" && !data.has("confirm"))
        throw Error("请确认数据来源为真机");
      return post<Page<Device>>("/devices", {
        devices: ids.map((sn) => ({
          serial: sn,
          source,
          channel,
          revision: device?.revision ?? 0,
          name: val("name").replaceAll("{sn}", sn),
          firmware: val("firmware"),
          topic: val("topic").replaceAll("{sn}", sn),
          enabled: data.has("enabled"),
          temperature: +val("temperature"),
          current: +val("current") || null,
          torque: +val("torque") || null,
        })),
      });
    },
    onSuccess: () => {
      void cache.invalidateQueries({ queryKey: ["fleet"] });
      onSaved();
    },
  });
  return (
    <form
      className={card}
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate(new FormData(e.currentTarget));
      }}
    >
      <h2 className="text-base font-semibold">
        {device ? "修改配置 · " + device.id : "接入设备"}
      </h2>
      <div className="grid gap-3 md:grid-cols-2">
        <label>
          数据来源
          <select
            className={field}
            disabled={!!device}
            value={source}
            onChange={(e) => setSource(e.target.value as Device["source"])}
          >
            <option value="simulation">仿真</option>
            <option value="live">真机</option>
          </select>
        </label>
        <label>
          接入方式
          <select
            className={field}
            value={channel}
            onChange={(e) => setChannel(e.target.value as Device["channel"])}
          >
            <option value="file">导入日志</option>
            <option value="http">HTTP 上报</option>
            <option value="mqtt">MQTT 订阅</option>
            <option value="dds">Go2 SDK · DDS 只读</option>
          </select>
        </label>
        <label>
          设备编号 · 多台用逗号分隔
          <input
            className={field}
            name="ids"
            required
            readOnly={!!device}
            placeholder="GO2-01, GO2-02"
            defaultValue={device?.serial ?? serial}
          />
        </label>
        <label>
          名称
          <input
            name="name"
            className={field}
            defaultValue={device?.name}
            placeholder="可选，支持 {sn} 占位符"
          />
        </label>
        <label>
          固件版本
          <input
            className={field}
            name="firmware"
            defaultValue={device?.firmware ?? "3.2.1"}
            required
          />
        </label>
        {channel === "mqtt" && (
          <label>
            订阅主题
            <input
              className={field}
              name="topic"
              defaultValue={device?.topic || "go2/{sn}/motor"}
              required
            />
          </label>
        )}
        {(
          [
            ["temperature", "温度 °C", device?.temperature ?? 95],
            ["current", "电流 A", device?.current],
            ["torque", "扭矩 N·m", device?.torque],
          ] as const
        ).map(([k, l, v]) => (
          <label key={k}>
            {l} · 阈值
            <input
              className={field}
              name={k}
              type="number"
              step="any"
              min=".001"
              required={k === "temperature"}
              placeholder="未标定可留空"
              defaultValue={v ?? ""}
            />
          </label>
        ))}
      </div>
      <p className="text-ink-muted">
        {
          {
            file: "保存后在设备详情中预览并导入 motor-log-v2 格式的 JSONL。",
            http: "保存后在设备详情查看接口地址和设备请求头。",
            mqtt: "需要启用已配置代理地址和授权主题前缀的采集节点。",
            dds: "需要在同一设备网络启动绑定该编号的 SDK 节点，确认网卡、DDS 域和固件。只接收状态。",
          }[channel]
        }
      </p>
      <div className="flex flex-wrap items-center gap-4">
        <label>
          <input
            name="enabled"
            type="checkbox"
            defaultChecked={device?.enabled ?? false}
          />{" "}
          启用采集
        </label>
        {source === "live" && (
          <label>
            <input type="checkbox" name="confirm" required /> 确认为真机数据源
          </label>
        )}
        <Button type="submit" disabled={save.isPending}>
          保存配置
        </Button>
      </div>
      {save.error && <p role="alert">{save.error.message}</p>}
    </form>
  );
}
export default function Devices() {
  const [source, filter] = useState("");
  const [offset, page] = useState(0);
  const [edit, select] = useState<Device>();
  const [serial, fill] = useState("");
  const [notice, msg] = useState("");
  const devices = useQuery({
    queryKey: ["fleet", "devices", source, offset],
    queryFn: () => get<Page<Device>>("/devices", { source, offset, limit: 30 }),
    refetchInterval: 10000,
  });
  const nodes = useQuery({
    queryKey: ["fleet", "nodes"],
    queryFn: () => get<{ items: NodeInfo[] }>("/nodes"),
    refetchInterval: 10000,
  });
  const found = useQuery({
    queryKey: ["fleet", "discover"],
    queryFn: () => get<{ items: { id: string; last_seen: number }[] }>("/discover"),
    enabled: false,
    retry: false,
  });
  const setup = (id = "", d?: Device) => {
    fill(id);
    select(d);
    msg("");
    document.getElementById("setup")?.scrollIntoView();
  };
  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-semibold">设备管理</h1>
        <Button onClick={() => setup()}>接入设备</Button>
      </div>
      <div className={card}>
        <div className="flex flex-wrap gap-4">
          {[
            ["", "全部"],
            ["simulation", "仿真"],
            ["live", "真机"],
          ].map(([k, v]) => (
            <button
              key={k}
              className={source === k ? "font-bold underline" : ""}
              onClick={() => {
                filter(k!);
                page(0);
              }}
            >
              {v}
            </button>
          ))}
          <span>{devices.data?.total ?? "—"} 台</span>
        </div>
        {notice && <p role="status">{notice}</p>}
        {devices.error && <p role="alert">{devices.error.message}</p>}
        {devices.data?.items.map((d) => (
          <div
            key={d.id}
            className="border-rule flex flex-wrap items-center justify-between gap-3 border-t pt-3"
          >
            <div className="min-w-0 break-all">
              <Link className={link} href={detail(d.id)}>
                {d.name || d.serial} · {environment(d)} →
              </Link>
              <p className="text-ink-muted text-xs">
                {d.serial} · {d.channel.toUpperCase()} · {d.owner || "无常驻节点"}
              </p>
            </div>
            <span>
              {!d.enabled
                ? "已暂停"
                : d.last_seen > Date.now() / 1000 - 60
                  ? "近期有采样"
                  : d.last_seen
                    ? "最近接收"
                    : "等待首帧"}{" "}
              · {stamp(d.last_seen)}
            </span>
            <Button size="sm" onClick={() => setup("", d)}>
              编辑
            </Button>
          </div>
        ))}
        {devices.data?.total === 0 && (
          <p>还没有登记设备。可从下方接入仿真日志或查找已上报的设备。</p>
        )}
        {devices.data && devices.data.total > 30 && (
          <div className="flex gap-3">
            <button disabled={!offset} onClick={() => page(offset - 30)}>
              上一页
            </button>
            <button
              disabled={offset + 30 >= devices.data.total}
              onClick={() => page(offset + 30)}
            >
              下一页
            </button>
          </div>
        )}
      </div>
      <section className={card}>
        <h2 className="font-semibold">采集节点</h2>
        {nodes.error?.message}
        {nodes.data?.items.length === 0 && (
          <p>暂未收到节点心跳。文件和 HTTP 接入无需常驻节点。</p>
        )}
        {nodes.data?.items.map((n) => (
          <div className="break-all" key={n.id}>
            <strong>
              {n.id} · {n.online ? "在线" : "离线"}
            </strong>{" "}
            · {stamp(n.heartbeat)}
            <p>
              {n.mqtt ? "MQTT " : ""}
              {n.dds} · 设备 {n.devices.length}/{n.capacity ?? "—"} · 接收{" "}
              {n.accepted ?? 0} · 拒绝 {n.rejected ?? 0} · 丢弃 {n.dropped ?? 0}
            </p>
            {n.devices.join(" / ")}
            {Object.entries(n.errors ?? {}).map(([k, e]) => (
              <p key={k}>
                {k} · {e}
              </p>
            ))}
          </div>
        ))}
      </section>
      <div id="setup">
        <Setup
          key={(edit?.id ?? serial) + (edit?.revision ?? 0) + notice}
          device={edit}
          serial={serial}
          onSaved={() => {
            select(undefined);
            fill("");
            filter("");
            page(0);
            msg("配置已保存。点击设备名称查看接入状态和历史数据。");
            window.scrollTo(0, 0);
          }}
        />
      </div>
      <div className={card}>
        <Button onClick={() => void found.refetch()} disabled={found.isFetching}>
          查找已上报的设备
        </Button>
        <p>仅查询已有遥测。旧数据保留原编号和来源，登记后新采样单独保存。</p>
        {found.error?.message}
        {found.data?.items.length === 0 && "暂无未登记的遥测来源"}
        {found.data?.items.map((d) => (
          <div key={d.id} className="flex flex-wrap items-center justify-between gap-2">
            <Link className={link} href={detail(d.id)}>
              {d.id} · 查看旧记录
            </Link>
            {stamp(d.last_seen)}
            <button className={link} onClick={() => setup(d.id)}>
              填入编号
            </button>
          </div>
        ))}
      </div>
    </div>
  );
}
