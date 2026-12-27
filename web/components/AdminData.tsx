"use client";

import { useEffect, useState } from "react";
import { ConsoleIcon } from "@/components/ConsoleIcon";
import { PageHeading, QuietState, StatGrid, ViewTabs } from "@/components/Workspace";
import { Button, DataTable, ErrorState, SkeletonRows, Td, Th } from "@/components/ui/primitives";
import {
  adminData, countLabels, dataError, formatBytes,
  type Backup, type Counts, type Overview, type Plan, type Result,
} from "@/lib/admin-data";
import { card, field, stamp } from "@/lib/fleet";

const tabs = [
  ["backups", "备份记录"], ["counts", "业务计数"],
  ["cleanup", "过期清理"], ["restore", "恢复指引"],
] as const;
type View = (typeof tabs)[number][0];
const command = [
  'systemctl status data-dog-pilot-backup.timer',
  'TOOL=deploy/pilot/backup/pilot_backup.py',
  'python3 -I -B "$TOOL" create --project "$SITE_PROJECT" --mode "$SITE_MODE" --env-file "$SITE_CONFIG" --directory "$BACKUP_DIR" --keep 0',
  'python3 -I -B "$TOOL" verify "$SNAPSHOT" --expect-sha256 "$DIGEST"',
  'python3 -I -B "$TOOL" drill "$SNAPSHOT" --expect-sha256 "$DIGEST"',
].join("\n");

function Recovery({ pg }: { pg: boolean }) {
  return (
    <section className={card}>
      <h2>{pg ? "PostgreSQL 备份与演练" : "SQLite 恢复步骤"}</h2>
      {pg ? (
        <>
          <p>管理端无法确认定时任务和离机副本状态。请由运维人员在发布目录执行二期备份工具。</p>
          <p className="text-ink-muted">按部署手册设置站点参数，保留发布结果和独立摘要。在隔离机指定快照目录及摘要后执行最后两条命令。</p>
          <pre className="overflow-x-auto rounded-md bg-paper-sunken p-3 text-xs leading-6">{command}</pre>
          <p>详细步骤见项目文档 docs/phase2-backup.md。演练通过后再安排维护窗口切换数据库。</p>
        </>
      ) : (
        <ol className="list-decimal space-y-2 pl-5 leading-relaxed">
          <li>在备份记录中选择目标副本，先校验，再执行恢复演练。核对各业务表计数和备份时间。</li>
          <li>维护窗口内停止采集、任务及全部写入服务，保全原库及其 WAL、SHM 文件。另行保存配置和本地队列。</li>
          <li>在受控主机上将选中的 dd-编号.sqlite3 复制到新的空目录，限制访问权限。原库和备份原件均保持不动。</li>
          <li>让同版本服务指向新副本，先隔离外发并核对设备、遥测、工单和告警。核验通过后再恢复采集。</li>
          <li>若核对失败，停写并切回保全的原库。另行核对快照之后产生的数据，防止漏记或重复补传。</li>
        </ol>
      )}
    </section>
  );
}

function CountTable({ counts, result }: { counts: Counts; result: Result | null }) {
  return (
    <section className={card}>
      <h2>业务计数</h2>
      <p className="text-ink-muted">当前统计限绑定站点。备份后的新增记录会造成数量差异。</p>
      <DataTable head={<>
        <Th>数据类别</Th><Th numeric>当前站点</Th>
        {result && <Th numeric>{result.drilled ? "演练库" : "备份"} · {result.id.slice(0, 8)}</Th>}
      </>}>
        {(Object.keys(countLabels) as (keyof Counts)[]).map((key) => (
          <tr key={key} className="border-b border-rule last:border-0">
            <Td>{countLabels[key]}</Td><Td numeric>{counts[key]?.toLocaleString("zh-CN") ?? "—"}</Td>
            {result && <Td numeric>{result.counts[key]?.toLocaleString("zh-CN") ?? "—"}</Td>}
          </tr>
        ))}
      </DataTable>
    </section>
  );
}

function History({ items, busy, check }: {
  items: Backup[];
  busy: boolean;
  check: (id: string, action: "verify" | "drill") => void;
}) {
  return (
    <section className={card}>
      <div className="dd-row"><h2>本地备份</h2><span className="text-ink-muted">共 {items.length} 份</span></div>
      <p className="text-ink-muted">校验比对 SHA-256、数据库完整性及业务计数。恢复演练使用独立临时库，完成后自动移除。</p>
      {!items.length ? (
        <QuietState icon="archive">暂无已登记的备份，点击「立即备份」创建首份快照。</QuietState>
      ) : (
        <DataTable head={<>
          <Th>创建时间 / 备份编号</Th><Th numeric>大小</Th><Th>最近校验</Th><Th>恢复演练</Th><Th>操作</Th>
        </>}>
          {items.map((item) => (
            <tr key={item.id} className="border-b border-rule last:border-0">
              <Td>
                <p className="whitespace-nowrap">{stamp(item.created_at)}</p>
                <code className="break-all text-xs text-ink-muted">{item.id}</code>
              </Td>
              <Td numeric>{formatBytes(item.bytes)}</Td>
              <Td>{item.changed ? <span className="text-critical">文件异常</span> : stamp(item.verified_at)}</Td>
              <Td>{item.drilled_at ? stamp(item.drilled_at) : "尚未演练"}</Td>
              <Td>
                <div className="flex gap-2 whitespace-nowrap">
                  <Button size="sm" disabled={busy} onClick={() => check(item.id, "verify")}>校验</Button>
                  <Button size="sm" disabled={busy || item.changed} onClick={() => check(item.id, "drill")}>恢复演练</Button>
                </div>
              </Td>
            </tr>
          ))}
        </DataTable>
      )}
    </section>
  );
}

export function AdminData() {
  const [data, setData] = useState<Overview | null>(null);
  const [view, setView] = useState<View>("backups");
  const [working, setWorking] = useState("正在读取存储概况");
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [result, setResult] = useState<Result | null>(null);
  const [days, setDays] = useState("30");
  const [confirm, setConfirm] = useState("");
  const [plan, setPlan] = useState<Plan | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    adminData.overview(controller.signal)
      .then((next) => { if (!controller.signal.aborted) setData(next); })
      .catch((e: unknown) => { if (!controller.signal.aborted) setError(dataError(e)); })
      .finally(() => { if (!controller.signal.aborted) setWorking(""); });
    return () => controller.abort();
  }, []);

  const busy = !!working;
  const online = !!data?.online;
  const pg = data?.engine === "postgresql";
  const clearPlan = () => { setPlan(null); setConfirm(""); };
  const switchView = (next: View) => {
    clearPlan();
    setView(next);
  };

  async function run(label: string, action?: () => Promise<string>, refresh = true) {
    if (working) return;
    setWorking(label);
    clearPlan();
    setError("");
    setMessage("");
    try {
      if (action) setMessage(await action());
      if (refresh) setData(await adminData.overview());
    } catch (e) {
      setError(dataError(e));
      if ((e as { status?: number })?.status === 403 || (e as { status?: number })?.status === 401) {
        setData(null);
        setResult(null);
      }
    } finally {
      setWorking("");
    }
  }

  function check(id: string, operation: "verify" | "drill") {
    const drill = operation === "drill";
    void run(drill ? "正在恢复并核对独立演练库" : "正在校验备份", async () => {
      const saved = await adminData.check(id, operation);
      setResult(saved);
      if (drill) setView("counts");
      return (drill ? "恢复演练通过，独立库计数与快照一致。业务库保持原状。" : "备份完整性校验通过。")
        + " 备份编号 " + id.slice(0, 8);
    });
  }

  return (
    <div className="dd-overview">
      <PageHeading title="数据管理" hint="查看站点存储和数据量，管理备份与恢复演练。">
        <button type="button" className="dd-secondary" disabled={busy}
          onClick={() => void run("正在刷新存储概况")}>
          <ConsoleIcon name="refresh" />刷新
        </button>
        {online && (
          <button type="button" className="dd-primary" disabled={busy}
            onClick={() => void run("正在创建一致性快照", async () => {
              const saved = await adminData.create();
              setResult(saved);
              setView("backups");
              return "备份已完成，快照大小 " + formatBytes(saved.bytes) + "。";
            })}>
            <ConsoleIcon name="plus" />立即备份
          </button>
        )}
      </PageHeading>
      {working && <p role="status" className="text-sm text-ink-muted">{working}…</p>}
      {message && <p role="status" className="text-sm text-ink">{message}</p>}
      {error && <ErrorState title={error} onRetry={() => void run("正在刷新存储概况")} />}
      {!data && busy && <SkeletonRows rows={4} />}
      {data && (
        <>
          <StatGrid cards={[
            ["stack", "数据库占用", formatBytes(data.database_bytes),
              pg ? "PostgreSQL 整库" : data.engine === "sqlite" ? "SQLite 含日志及共享内存" : "当前不可用"],
            ["chart", "遥测记录", data.counts.telemetry_events, "绑定站点的原始记录", () => switchView("counts")],
            ["archive", "本地备份", online ? data.items.length : "—",
              online ? "服务端登记的副本" : "在线管理未启用"],
            ["device", "备份盘可用", formatBytes(data.free_bytes), online ? "当前可用空间" : "请在运维主机核对"],
          ]} />
          {data.reason && <p role="status" className="text-sm text-ink-muted">{data.reason}</p>}
          <ViewTabs<View> label="数据管理视图" items={online ? tabs : tabs.filter(([k]) => k === "counts" || k === "restore")}
            active={!online && (view === "backups" || view === "cleanup") ? "restore" : view} onChange={switchView} />
          {view === "counts" ? (
            <CountTable counts={data.counts} result={online ? result : null} />
          ) : !online || view === "restore" ? (
            pg || online ? <Recovery pg={pg} /> :
              <section className={card}><h2>整库操作已停用</h2><p>请由运维人员核对数据库类型及站点隔离配置。</p></section>
          ) : view === "backups" ? (
            <History items={data.items} busy={busy} check={check} />
          ) : (
            <section className={card}>
              <h2>过期备份清理</h2>
              <p className="text-ink-muted">仅清理本服务登记的过期副本，保留最新有效备份。文件异常时跳过，业务数据不参与清理。</p>
              <div className="flex flex-wrap items-end gap-3">
                <label className="space-y-1">保留天数
                  <input className={field} type="number" min={1} max={3650} value={days} disabled={busy}
                    onChange={(e) => { clearPlan(); setDays(e.target.value); }} />
                </label>
                <Button disabled={busy || !Number.isInteger(+days) || +days < 1 || +days > 3650}
                  onClick={() => void run("正在逐份校验并预览", async () => {
                    setPlan(await adminData.preview(+days));
                    return "";
                  }, false)}>预览清理</Button>
              </div>
              {plan && (
                <>
                  <p>可清理 {plan.ids.length} 份，预计释放 {formatBytes(plan.bytes)}，跳过异常 {plan.skipped} 份。</p>
                  <p className="text-ink-muted">保留的最新有效备份　{plan.protected_id ?? "暂无有效备份"}</p>
                  {plan.ids.length > 0 && (
                    <>
                      <DataTable head={<><Th>待清理编号</Th><Th>创建时间</Th><Th numeric>大小</Th></>}>
                        {plan.ids.map((id) => {
                          const item = data.items.find((r) => r.id === id);
                          return <tr key={id}><Td>{id}</Td><Td>{item ? stamp(item.created_at) : "—"}</Td>
                            <Td numeric>{formatBytes(item?.bytes ?? null)}</Td></tr>;
                        })}
                      </DataTable>
                      <p className="text-critical">删除后无法撤销。预览有效至 {stamp(plan.expires_at)}。</p>
                      <div className="flex flex-wrap items-end gap-3">
                        <label className="space-y-1">输入「确认清理」
                          <input value={confirm} className={field} autoComplete="off" disabled={busy}
                            onChange={(e) => setConfirm(e.target.value)} />
                        </label>
                        <Button variant="danger" disabled={busy || confirm !== "确认清理"}
                          onClick={() => void run("正在重新校验并清理", async () => {
                            const done = await adminData.cleanup(plan.preview_id, confirm);
                            setResult(null);
                            return "已清理 " + done.removed + " 份过期备份，释放 " + formatBytes(done.bytes) + "。";
                          })}>确认删除</Button>
                        <Button disabled={busy} onClick={clearPlan}>取消</Button>
                      </div>
                    </>
                  )}
                </>
              )}
            </section>
          )}
        </>
      )}
    </div>
  );
}
