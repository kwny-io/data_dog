"use client";

import Link from "next/link";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { AssetEditor, type Asset } from "@/components/DeviceLifecycle";
import { Button } from "@/components/ui/primitives";
import {
  card, detail, environment, field, get, link, stamp, type Device, type Page,
} from "@/lib/fleet";

type Assets = Page<{ device: Device; asset: Asset; active: number }> & {
  groups: { name: string; count: number }[];
};

export default function AssetPage() {
  const [source, setSource] = useState("");
  const [group, setGroup] = useState<string | null>(null);
  const [term, type] = useState("");
  const [search, submit] = useState("");
  const [offset, move] = useState(0);
  const query = useQuery({
    queryKey: ["fleet", "assets", source, group, search, offset],
    queryFn: () => get<Assets>("/assets", {
      source, group: group ?? "", ungrouped: String(group === ""), search, offset, limit: 25,
    }),
    refetchOnWindowFocus: false,
  });
  const data = query.data;
  function choose(name: string | null) {
    setGroup(name);
    move(0);
  }
  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-semibold">设备分组与档案</h1>
        <Link className={link} href={{ pathname: "/devices" }}>接入设备 →</Link>
      </div>
      <section className={card}>
        <form className="flex flex-wrap items-end gap-3" onSubmit={e => {
          e.preventDefault();
          submit(term.trim());
          move(0);
        }}>
          <label>数据来源
            <select className={field} value={source} onChange={e => {
              setSource(e.target.value);
              choose(null);
            }}>
              <option value="">全部来源</option>
              <option value="simulation">仿真</option>
              <option value="live">真机</option>
            </select>
          </label>
          <label className="min-w-40 flex-1">设备编号或组名
            <input className={field} value={term} maxLength={100}
              onChange={e => type(e.target.value)} placeholder="输入关键词" />
          </label>
          <Button type="submit">搜索</Button>
          <Button type="button" onClick={() => {
            type("");
            submit("");
            choose(null);
          }}>清除筛选</Button>
        </form>
        <div className="flex max-h-52 flex-wrap gap-2 overflow-y-auto">
          <Button size="sm" variant={group === null ? "primary" : "secondary"}
            onClick={() => choose(null)}>全部分组</Button>
          {data?.groups.map(g => (
            <Button key={g.name} className="max-w-full break-all" size="sm"
              variant={group === g.name ? "primary" : "secondary"} onClick={() => choose(g.name)}>
              {g.name || "未分组"} · {g.count}
            </Button>
          ))}
        </div>
        <p className="text-xs text-ink-muted">
          组内台数按数据来源统计。编辑档案时填写相同组名即可归组，留空可移出分组。
          仿真与真机的设备档案、工时及部件历史分别记录。
        </p>
      </section>
      <section className={card}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="break-all font-semibold">
            {group === null ? "全部分组" : group || "未分组"} · 匹配 {data?.total ?? "—"} 台
          </h2>
          <Button size="sm" onClick={() => void query.refetch()}>刷新档案</Button>
        </div>
        {query.isLoading && <p>正在读取设备档案…</p>}
        {query.error && <p role="alert">{query.error.message}</p>}
        {data && data.items.length === 0 && <p>当前筛选范围内没有设备。</p>}
        {data?.items.map(({ device: d, asset, active }) => (
          <article key={d.id} className="space-y-2 border-t border-rule pt-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <Link className={link + " break-all"} href={detail(d.id)}>
                {environment(d)} · {d.name ? d.name + " / " : ""}{d.serial} →
              </Link>
              <Link className={link} href={{ pathname: detail(d.id), hash: "lifecycle" }}>
                在用部件 {active} · 维修与换件 →
              </Link>
            </div>
            <AssetEditor key={asset.revision} id={d.id} asset={asset} />
            {asset.updated != null && (
              <p className="text-xs text-ink-muted">档案更新于 {stamp(asset.updated)}</p>
            )}
          </article>
        ))}
        {data && (offset > 0 || data.total > 25) && (
          <div className="flex items-center gap-3">
            <Button disabled={!offset} onClick={() => move(offset - 25)}>上一页</Button>
            <span>第 {offset / 25 + 1} 页</span>
            <Button disabled={offset + 25 >= data.total} onClick={() => move(offset + 25)}>下一页</Button>
          </div>
        )}
      </section>
    </div>
  );
}
