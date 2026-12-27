"use client";

import { PageHeading, QuietState, StatGrid, ViewTabs } from "@/components/Workspace";
import { ConsoleIcon } from "@/components/ConsoleIcon";
import Link from "next/link";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { AssetEditor, type Asset } from "@/components/DeviceLifecycle";
import { Button } from "@/components/ui/primitives";
import {
  card,
  detail,
  environment,
  field,
  get,
  link,
  stamp,
  type Device,
  type Page,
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
    queryFn: () =>
      get<Assets>("/assets", {
        source,
        group: group ?? "",
        ungrouped: String(group === ""),
        search,
        offset,
        limit: 25,
      }),
    refetchOnWindowFocus: false,
  });
  const data = query.data;
  function choose(name: string | null) {
    setGroup(name);
    move(0);
  }
  return (
    <div>
      <PageHeading icon="archive" title="设备分组与档案" hint="按数据来源查找设备，维护分组和档案信息">
        <button
          type="button"
          onClick={() => void query.refetch()}
          disabled={query.isFetching}
        >
          <ConsoleIcon name="refresh" />
          刷新档案
        </button>
        <Link href="/devices">
          <ConsoleIcon name="plus" />
          接入设备
        </Link>
      </PageHeading>
      <ViewTabs
        label="档案来源"
        items={[
          ["", "全部来源"],
          ["simulation", "仿真"],
          ["live", "真机"],
        ]}
        active={source}
        onChange={(value) => {
          setSource(value);
          choose(null);
        }}
      />
      <div className="dd-overview">
        <StatGrid motifs={["prism", "layers", "orbit", "scope"]}
          cards={[
            [
              "device",
              "设备档案",
              data?.groups.reduce((sum, g) => sum + g.count, 0),
              "当前来源",
            ],
            [
              "archive",
              "未分组",
              data && (data.groups.find((g) => !g.name)?.count ?? 0),
              "尚未设置组名",
            ],
            [
              "stack",
              "设备分组",
              data?.groups.filter((g) => g.name).length,
              "已命名的分组",
            ],
            ["search", "匹配设备", data?.total, "当前筛选结果"],
          ]}
        />
        <section className={card}>
          <h2>筛选档案</h2>
          <form
            className="flex flex-wrap items-end gap-3"
            onSubmit={(e) => {
              e.preventDefault();
              submit(term.trim());
              move(0);
            }}
          >
            <label className="min-w-40 flex-1">
              设备编号或组名
              <input
                className={field}
                value={term}
                maxLength={100}
                onChange={(e) => type(e.target.value)}
                placeholder="输入关键词"
              />
            </label>
            <Button type="submit" variant="primary">
              <ConsoleIcon name="search" size={16} />
              搜索
            </Button>
            <Button
              type="button"
              onClick={() => {
                setSource("");
                type("");
                submit("");
                choose(null);
              }}
            >
              清除筛选
            </Button>
          </form>
          <div className="flex max-h-52 flex-wrap gap-2 overflow-y-auto">
            <Button
              size="sm"
              variant={group === null ? "primary" : "secondary"}
              onClick={() => choose(null)}
            >
              全部分组
            </Button>
            {data?.groups.map((g) => (
              <Button
                key={g.name}
                className="max-w-full break-all"
                size="sm"
                variant={group === g.name ? "primary" : "secondary"}
                onClick={() => choose(g.name)}
              >
                {g.name || "未分组"} · {g.count}
              </Button>
            ))}
          </div>
          <p className="text-ink-muted text-xs">
            组内台数按数据来源统计。编辑档案时填写相同组名即可归组，留空可移出分组。
            仿真与真机的设备档案、工时及部件历史分别记录。
          </p>
        </section>
        <section className={card}>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="font-semibold break-all">
              {group === null ? "全部分组" : group || "未分组"} · 匹配{" "}
              {data?.total ?? "—"} 台
            </h2>
          </div>
          {query.isLoading && <p>正在读取设备档案…</p>}
          {query.error && <p role="alert">{query.error.message}</p>}
          {data && data.items.length === 0 && (
            <QuietState icon="archive">
              当前筛选范围内没有设备。
              {!search && group === null && (
                <Link className="dd-inline w-fit" href="/devices">
                  前往设备管理 <ConsoleIcon name="arrow" size={15} />
                </Link>
              )}
            </QuietState>
          )}
          {data?.items.map(({ device: d, asset, active }) => (
            <article key={d.id} className="border-rule space-y-2 border-t pt-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <Link className={link + " break-all"} href={detail(d.id)}>
                  {environment(d)} · {d.name ? d.name + " / " : ""}
                  {d.serial} →
                </Link>
                <Link
                  className={link}
                  href={{ pathname: detail(d.id), hash: "lifecycle" }}
                >
                  在用部件 {active} · 维修与换件 →
                </Link>
              </div>
              <AssetEditor key={asset.revision} id={d.id} asset={asset} />
              {asset.updated != null && (
                <p className="text-ink-muted text-xs">
                  档案更新于 {stamp(asset.updated)}
                </p>
              )}
            </article>
          ))}
          {data && (offset > 0 || data.total > 25) && (
            <div className="flex items-center gap-3">
              <Button disabled={!offset} onClick={() => move(offset - 25)}>
                上一页
              </Button>
              <span>第 {offset / 25 + 1} 页</span>
              <Button
                disabled={offset + 25 >= data.total}
                onClick={() => move(offset + 25)}
              >
                下一页
              </Button>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
