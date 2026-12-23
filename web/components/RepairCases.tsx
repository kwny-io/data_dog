"use client";

import { useState } from "react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/primitives";
import { card, field, get, link, stamp } from "@/lib/fleet";
import { componentName } from "@/lib/vocabulary";

type Source = "simulation" | "live";
type Example = {
  id: string; device_id: string; component: string; updated: number; title: string;
  repair: string; review: string; signals: string[]; matched?: string[]; same_device?: boolean;
};
type Results = { source: Source; items: Example[]; truncated: boolean };
const units: Record<string, string> = { temperature: "温度", current: "电流", torque: "扭矩" };
const sourceName = (source: Source) => source === "simulation" ? "仿真" : "真机";

function Examples({ data }: { data: Results }) {
  return (
    <div className="space-y-2 text-sm">
      {data.truncated && <p>仅检查了最近 1,000 张已关闭工单。</p>}
      {!data.items.length && <p>没有符合条件的复检通过案例。</p>}
      {data.items.map(item => (
        <article className="space-y-1 break-words rounded-lg border border-rule p-3" key={item.id}>
          <h4 className="font-medium">{item.title}</h4>
          <p className="text-xs text-ink-muted">
            {sourceName(data.source)} · {item.device_id} · {componentName(item.component)} · {stamp(item.updated)}
          </p>
          {item.matched && <p className="text-xs">
            同部件编号 · {item.same_device ? "同设备" : "其他设备"} · {item.matched.length
              ? "共同预警指标 " + item.matched.map(s => units[s]).join("、") : "无共同预警指标记录"}
          </p>}
          <p>维修记录 · {item.repair}</p>
          <p>复检记录 · {item.review}</p>
          <Link className={link} href={{ pathname: "/maintenance", query: { order_id: item.id } }}>
            查看工单 →
          </Link>
        </article>
      ))}
    </div>
  );
}

function Library({ source }: { source: Source }) {
  const [input, edit] = useState("");
  const [q, search] = useState("");
  const [offset, move] = useState(0);
  const query = useQuery({
    queryKey: ["fleet", "repair-cases", source, q, offset],
    queryFn: () => get<Results & { total: number }>("/repair-cases", { source, q, offset, limit: 5 }),
  });
  const data = query.data?.source === source ? query.data : undefined;
  return (
    <>
      <form className="flex flex-wrap items-center gap-2" onSubmit={e => {
        e.preventDefault();
        move(0);
        search(input.trim());
      }}>
        <input type="search" className={field + " max-w-sm"} aria-label="维修案例关键词"
          placeholder="设备编号、部件编号、标题、维修或复检记录" maxLength={100}
          value={input} onChange={e => edit(e.target.value)} />
        <Button type="submit" size="sm">查询案例</Button>
      </form>
      {query.isPending && <p>正在查询维修记录…</p>}
      {query.error && <p role="alert">{query.error.message}</p>}
      {data && <>
        <Examples data={data} />
        <div className="flex items-center gap-2">
          <span>匹配 {data.total} 条</span>
          {offset > 0 && <Button size="sm" onClick={() => move(offset - 5)}>上一页</Button>}
          {offset + 5 < data.total && <Button size="sm" onClick={() => move(offset + 5)}>下一页</Button>}
        </div>
      </>}
    </>
  );
}

export function RepairCases({ source }: { source: Source }) {
  const [open, toggle] = useState(false);
  return (
    <details className={card} onToggle={e => toggle(e.currentTarget.open)}>
      <summary className="cursor-pointer font-semibold">维修知识库 · {sourceName(source)}</summary>
      {open && <Library key={source} source={source} />}
    </details>
  );
}

export function SimilarRepairs({ orderId }: { orderId: string }) {
  const [open, toggle] = useState(false);
  const query = useQuery({
    queryKey: ["fleet", "similar-repairs", orderId],
    queryFn: () => get<Results>("/orders/" + encodeURIComponent(orderId) + "/similar-repairs"),
    enabled: open,
    retry: false,
  });
  return (
    <details className="space-y-2" onToggle={e => toggle(e.currentTarget.open)}>
      <summary className="cursor-pointer">相似维修案例</summary>
      <p className="text-xs text-ink-muted">
        同来源、同部件编号的复检通过记录，优先展示共同预警指标较多的案例，最多 3 条。
        请核对实际部件与工况，历史处置不能直接证明本次故障原因。
      </p>
      {open && query.isPending && <p>正在匹配…</p>}
      {query.error && <p role="alert">{query.error.message}</p>}
      {query.data && <Examples data={query.data} />}
    </details>
  );
}
