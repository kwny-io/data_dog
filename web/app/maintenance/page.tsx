"use client";
import { Suspense, useState } from "react";
import { PageHeading, QuietState, StatGrid, ViewTabs } from "@/components/Workspace";
import { ConsoleIcon } from "@/components/ConsoleIcon";
import { useFleetOverview } from "@/components/FleetSummary";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/primitives";
import { MaintenancePlans } from "@/components/MaintenancePlans";
import { RepairCases, SimilarRepairs } from "@/components/RepairCases";
import { RepairStats } from "@/components/RepairStats";
import { componentName } from "@/lib/vocabulary";
import {
  card,
  detail,
  field,
  get,
  link,
  post,
  stamp,
  type Page,
  type Order,
} from "@/lib/fleet";

const states = {
  open: "待派工",
  assigned: "维修中",
  review: "待复检",
  closed: "已关闭",
};
const labels: Record<string, string> = {
  approve: "保养审批",
  create: "建单",
  warning: "关联预警",
  assign: "派工",
  repair: "提交复检",
  pass: "复检通过",
  return: "退回维修",
};
type RepairMetrics = {
  failure_hours?: number | null;
  interval_hours?: number | null;
  repair_cost_fen?: number | null;
  repair_minutes?: number | null;
};

function Ticket({ item }: { item: Order & RepairMetrics }) {
  const [note, describe] = useState("");
  const [owner, assign] = useState("");
  const [hours, record] = useState(String(item.failure_hours ?? ""));
  const [cost, setCost] = useState(
    item.repair_cost_fen == null ? "" : (item.repair_cost_fen / 100).toFixed(2),
  );
  const [minutes, setMinutes] = useState(String(item.repair_minutes ?? ""));
  const [interval, setIntervalHours] = useState(String(item.interval_hours ?? ""));
  const positive = (s: string) => !s || (+s > 0 && +s <= 1e7);
  const invalid =
    item.state === "assigned" &&
    ((!!cost && (!/^\d+(\.\d{1,2})?$/.test(cost) || +cost > 1e7)) ||
      !positive(minutes) ||
      !Number.isInteger(+minutes) ||
      !positive(interval) ||
      !positive(hours));
  const cache = useQueryClient();
  const change = useMutation({
    mutationFn: (action: string) =>
      post("/orders/" + item.id, {
        revision: item.revision,
        action,
        note: note.trim(),
        owner: owner.trim(),
        ...(action === "repair"
          ? {
              failure_hours: hours ? +hours : null,
              interval_hours: interval ? +interval : null,
              repair_minutes: minutes ? +minutes : null,
              repair_cost_fen: cost ? Math.round(+cost * 100) : null,
            }
          : {}),
      }),
    onSuccess: async () => {
      await Promise.all(
        ["fleet", "alerts", "summary", "feedback"].map((k) =>
          cache.invalidateQueries({ queryKey: [k] }),
        ),
      );
    },
  });
  return (
    <article className={card}>
      <div className="flex flex-wrap justify-between gap-3">
        <h2 className="font-semibold">
          {item.urgent && "紧急 · "}
          {item.title}
        </h2>
        <strong>{states[item.state]}</strong>
      </div>
      <p className="break-all">
        {item.device_id.startsWith("fleet.") ? (
          <Link className={link} href={detail(item.device_id)}>
            {item.device_id}
          </Link>
        ) : (
          item.device_id
        )}{" "}
        · {componentName(item.component)} · {item.owner || "未分派"} · 计划{" "}
        {stamp(item.due)}
      </p>
      <details>
        <summary className="cursor-pointer">
          处理记录 · {item.history.length} 步
        </summary>
        <p className="break-all">
          工单 {item.id} {item.event_id && " · 告警 " + item.event_id}
        </p>
        {item.history.map((e, i) => (
          <p key={i} className="break-all">
            {stamp(e.at)} · {labels[e.action]}
            {e.actor && <> · 操作人 {e.actor}</>}
            {e.owner && e.owner !== e.actor && <> · 负责人 {e.owner}</>}
            {e.note && <> · {e.note}</>}
            {e.action === "repair" && <RepairValues data={e as RepairMetrics} />}
            {e.warning_id && e.start != null && (
              <>
                {" · "}
                <Link
                  className={link}
                  href={{
                    pathname: detail(item.device_id),
                    query: { at: e.start, component: item.component },
                  }}
                >
                  回放预警起点 →
                </Link>
                <span className="text-ink-muted block text-xs">
                  {e.signal} 峰值 {e.peak} · 证据 {e.peak_event} · 预警 {e.warning_id}
                </span>
              </>
            )}
          </p>
        ))}
      </details>
      {item.state !== "closed" && <SimilarRepairs orderId={item.id} />}
      {item.state !== "closed" && (
        <div className="space-y-2">
          {item.state === "open" && (
            <input
              className={field}
              value={owner}
              placeholder="负责人"
              maxLength={80}
              onChange={(e) => assign(e.target.value)}
            />
          )}
          {item.state === "assigned" && (
            <div className="space-y-2">
              <div className="grid gap-3 sm:grid-cols-3">
                <label>
                  维修总费用（元）
                  <input
                    className={field}
                    inputMode="decimal"
                    value={cost}
                    onChange={(e) => setCost(e.target.value)}
                    placeholder="人民币，可填 0"
                  />
                </label>
                <label>
                  实际维修用时（分钟）
                  <input
                    className={field}
                    inputMode="numeric"
                    value={minutes}
                    onChange={(e) => setMinutes(e.target.value)}
                    placeholder="正整数"
                  />
                </label>
                <label>
                  距上次故障运行小时数
                  <input
                    className={field}
                    inputMode="decimal"
                    value={interval}
                    onChange={(e) => setIntervalHours(e.target.value)}
                    placeholder="首故障或预防性维修留空"
                  />
                </label>
              </div>
              <input
                className={field}
                type="number"
                min="0"
                max="10000000"
                placeholder="仅在确认实际失效时填写部件累计运行小时数，预防性维修留空"
                value={hours}
                onChange={(e) => record(e.target.value)}
              />
              <p className="text-ink-muted text-xs">
                各项选填。退回后请核对整单累计费用和用时。故障间隔按同一设备上次修复到本次失效的实际运行时长填写，同一次故障只登记一单。
              </p>
              {invalid && (
                <p role="alert">
                  金额须为非负数且最多两位小数，时长须为正数，分钟须为整数。各项上限为一千万。
                </p>
              )}
            </div>
          )}
          <textarea
            className={field}
            value={note}
            maxLength={2000}
            placeholder={
              item.state === "review"
                ? "复检结果与依据"
                : item.state === "assigned"
                  ? "维修措施与更换记录"
                  : "派工说明"
            }
            onChange={(e) => describe(e.target.value)}
          />
          <div className="flex gap-3">
            {{ open: ["assign"], assigned: ["repair"], review: ["pass", "return"] }[
              item.state
            ].map((action) => (
              <Button
                key={action}
                disabled={
                  !note.trim() ||
                  invalid ||
                  change.isPending ||
                  (action === "assign" && !owner.trim())
                }
                onClick={() => change.mutate(action)}
              >
                {labels[action]}
              </Button>
            ))}
          </div>
          {change.error && <p role="alert">{change.error.message}</p>}
        </div>
      )}
    </article>
  );
}
function RepairValues({ data }: { data: RepairMetrics }) {
  const values = [
    data.repair_cost_fen == null ? "" : "¥" + (data.repair_cost_fen / 100).toFixed(2),
    data.repair_minutes == null ? "" : "维修 " + data.repair_minutes + " 分钟",
    data.interval_hours == null ? "" : "故障间隔 " + data.interval_hours + " 小时",
    data.failure_hours == null ? "" : "失效时部件工时 " + data.failure_hours + " 小时",
  ].filter(Boolean);
  return values.length ? (
    <span className="block text-sm">{values.join(" · ")}</span>
  ) : null;
}

function Orders() {
  const params = useSearchParams();
  const device_id = params.get("device") || "",
    event_id = params.get("event") || "",
    order_id = params.get("order_id") || "";
  const [offset, page] = useState(0);
  const [source, view] = useState<"simulation" | "live">("simulation");
  const result = useQuery({
    queryKey: ["fleet", "orders", device_id, event_id, offset, order_id],
    queryFn: () =>
      get<Page<Order>>("/orders", { device_id, event_id, order_id, limit: 25, offset }),
    refetchInterval: 15000,
  });
  const { data: fleet } = useFleetOverview();
  const filtered = !!(device_id || event_id || order_id);
  const [tab, select] = useState("orders");
  const showOrders = filtered || tab === "orders";
  return (
    <div>
      <PageHeading icon="repair" title="维修工单" hint="跟进故障处置与复检，查看维护计划和维修记录">
        {filtered && (
          <Link
            href="/maintenance"
            className="dd-secondary"
            onClick={() => {
              page(0);
              select("orders");
            }}
          >
            查看全部工单
          </Link>
        )}
        <Link href="/alerts" className="dd-secondary">
          <ConsoleIcon name="alert" />
          查看告警
        </Link>
        <Link href="/monitor">
          <ConsoleIcon name="monitor" />
          设备预警
        </Link>
      </PageHeading>
      {!filtered && (
        <ViewTabs
          label="维修视图"
          active={tab}
          onChange={select}
          items={[
            ["orders", "全部工单"],
            ["plans", "维护审批"],
            ["stats", "维修分析"],
          ]}
        />
      )}
      <div
        className={filtered ? "dd-overview mt-5" : "dd-overview"}
        hidden={!showOrders}
      >
        {!filtered && (
        <StatGrid motifs={["layers", "flux", "dial", "verified"]}
            cards={[
              ["stack", "工单总数", result.data?.total, "全部来源"],
              ["alert", "紧急工单", fleet?.urgent, "未关闭的紧急工单"],
              ["repair", "待办工单", fleet?.pending, "含待复检工单"],
              ["check", "待复检", fleet?.review, "维修后等待验收"],
            ]}
          />
        )}
        <section className={card}>
          <h2>
            {filtered ? "关联工单" : "全部来源工单"} · {result.data?.total ?? "—"}
          </h2>
          <p className="text-ink-muted">
            从
            <Link className={link} href="/alerts">
              已确认告警
            </Link>
            或
            <Link className={link} href="/monitor">
              设备预警
            </Link>
            建单。复检通过后自动关闭关联告警并记录维修反馈。
          </p>
          {result.error && <p role="alert">{result.error.message}</p>}
          {result.isLoading && "正在读取…"}
          {result.data?.total === 0 && <QuietState icon="repair">暂无工单</QuietState>}
        </section>
        {result.data?.items.map((o) => (
          <Ticket key={o.id + o.revision} item={o} />
        ))}
        <div className="flex gap-4">
          {offset > 0 && <Button onClick={() => page(offset - 25)}>上一页</Button>}
          {offset + 25 < (result.data?.total ?? 0) && (
            <Button onClick={() => page(offset + 25)}>下一页</Button>
          )}
        </div>
      </div>
      {!filtered && (
        <section className="dd-overview" hidden={showOrders}>
          <div className="dd-row">
            <h2 className="dd-section-title">维护计划与分析</h2>
            <div className="dd-segment" role="group" aria-label="维护来源">
              {(["simulation", "live"] as const).map((s) => (
                <button
                  type="button"
                  key={s}
                  aria-pressed={source === s}
                  onClick={() => view(s)}
                >
                  {s === "simulation" ? "仿真" : "真机"}
                </button>
              ))}
            </div>
          </div>
          <div hidden={tab !== "plans"}>
            <MaintenancePlans key={source} source={source} />
          </div>
          <div className="dd-overview" hidden={tab !== "stats"}>
            <RepairStats source={source} />
            <RepairCases key={"cases-" + source} source={source} />
          </div>
        </section>
      )}
    </div>
  );
}
export default function MaintenancePage() {
  return (
    <Suspense fallback="正在读取…">
      <Orders />
    </Suspense>
  );
}
