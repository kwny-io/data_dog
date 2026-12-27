"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { request } from "@/lib/api/client";
import {
  accountField, accountMessage, auditLabels, roleDescriptions, roleLabels, roles,
  type Account, type AccountDirectory, type AdminRole,
} from "@/lib/admin-users";
import { ConsoleIcon } from "./ConsoleIcon";
import { PageHeading, QuietState, StatGrid, ViewTabs } from "./Workspace";
import {
  Badge, Button, DataTable, ErrorState, Pagination, SkeletonRows, Td, Th,
} from "./ui/primitives";

const base = "/v1/admin/users";
const tabs = [["accounts", "账号列表"], ["roles", "角色与职责"], ["audit", "操作记录"]] as const;
const headings = { create: "新建账号", edit: "编辑账号", password: "重置密码", revoke: "撤销会话" };
type Editor = { kind: "create" } | { kind: "edit" | "password" | "revoke"; user: Account };
const pageSize = 15;

function date(seconds: number | null) {
  return seconds === null ? "尚未登录" : new Date(seconds * 1000).toLocaleString("zh-CN", {
    year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
  });
}

export function AdminUsers() {
  const [directory, setDirectory] = useState<AccountDirectory>();
  const [tab, setTab] = useState<(typeof tabs)[number][0]>("accounts");
  const [editor, setEditor] = useState<Editor>();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setError("");
    try {
      const result = await request<AccountDirectory>(base, { signal });
      if (!signal?.aborted) setDirectory(result);
    } catch (err) {
      if (!signal?.aborted) {
        setDirectory(undefined);
        setError(accountMessage(err));
      }
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    return () => controller.abort();
  }, [load]);

  function open(choice: Editor) {
    setNotice("");
    setEditor(choice);
  }

  const users = directory?.users;
  const admins = users?.filter((user) => user.enabled && user.role === "admin").length;
  const sessions = users?.reduce((n, user) => n + user.active_sessions, 0);
  return (
    <div className="dd-overview">
      <PageHeading title="用户管理" hint="管理本站账号、角色和登录会话">
        {!editor && <>
          <button type="button" disabled={loading} onClick={() => { setNotice(""); void load(); }}>
            <ConsoleIcon name="refresh" size={16} />{loading ? "刷新中" : "刷新"}
          </button>
          <button type="button" className="dd-primary" disabled={!directory || loading}
            onClick={() => open({ kind: "create" })}>
            <ConsoleIcon name="plus" size={16} />新建账号
          </button>
        </>}
      </PageHeading>
      <StatGrid cards={[
        ["stack", "全部账号", users?.length, "本站登记的个人账号"],
        ["check", "已启用", users?.filter((user) => user.enabled).length, "允许登录的账号"],
        ["panel", "系统管理员", admins, "至少保留一名有效管理员"],
        ["time", "有效会话", sessions, "未过期且未撤销的登录"],
      ]} />
      {error && <ErrorState title={error} onRetry={() => void load()} />}
      {notice && <p className="text-sm text-confirmed" role="status">{notice}</p>}
      {loading && !directory && <SkeletonRows rows={5} />}
      {directory && (editor ? (
        <AccountEditor editor={editor} actor={directory.actor} onlyAdmin={admins === 1}
          cancel={() => setEditor(undefined)}
          saved={(message) => {
            setEditor(undefined);
            setTab("accounts");
            setNotice(message);
            setDirectory(undefined);
            void load();
          }}
        />
      ) : (
        <>
          <ViewTabs label="用户管理视图" items={tabs} active={tab}
            onChange={(key) => { setTab(key); setNotice(""); }} />
          {tab === "accounts" && (
            <MemberTable directory={directory} open={open} loading={loading} />
          )}
          {tab === "roles" && (
            <section className="dd-card dd-section space-y-4">
              <h2>角色与职责</h2>
              <DataTable head={<><Th>角色</Th><Th>主要职责</Th><Th numeric>已启用账号</Th></>}>
                {roles.map((role) => (
                  <tr className="border-rule border-b last:border-b-0" key={role}>
                    <Td className="whitespace-nowrap font-medium">{roleLabels[role]}</Td>
                    <Td>{roleDescriptions[role]}</Td>
                    <Td numeric>{directory.users.filter((u) => u.role === role && u.enabled).length}</Td>
                  </tr>
                ))}
              </DataTable>
            </section>
          )}
          {tab === "audit" && <AuditTable rows={directory.audit} />}
        </>
      ))}
    </div>
  );
}

function MemberTable({ directory, open, loading }: {
  directory: AccountDirectory; open: (editor: Editor) => void; loading: boolean;
}) {
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState("all");
  const [offset, setOffset] = useState(0);
  const keyword = query.trim().toLowerCase();
  const matches = directory.users.filter((user) =>
    (user.username.toLowerCase().includes(keyword) || roleLabels[user.role].includes(keyword)) &&
    (status === "all" || user.enabled === (status === "enabled"))
  );
  const start = offset < matches.length ? offset : 0;
  const rows = matches.slice(start, start + pageSize);

  return (
    <section className="dd-card dd-section space-y-4">
      <div className="dd-row flex-wrap gap-3">
        <h2>账号列表 · {matches.length} 人</h2>
        <div className="flex w-full flex-wrap gap-2 sm:w-auto">
          <input className={accountField + " sm:max-w-56"} type="search" value={query}
            placeholder="搜索登录名或角色" aria-label="搜索登录名或角色"
            onChange={(event) => { setQuery(event.target.value); setOffset(0); }} />
          <select className={accountField + " sm:max-w-32"} aria-label="筛选账号状态" value={status}
            onChange={(event) => { setStatus(event.target.value); setOffset(0); }}>
            <option value="all">全部状态</option>
            <option value="enabled">已启用</option>
            <option value="disabled">已停用</option>
          </select>
        </div>
      </div>
      {rows.length === 0 ? <QuietState icon="search">没有符合条件的账号，请调整筛选条件。</QuietState> : (
        <DataTable head={<>
          <Th>登录名</Th><Th>角色</Th><Th>状态</Th><Th>最近登录</Th><Th numeric>有效会话</Th><Th>操作</Th>
        </>}>
          {rows.map((user) => (
            <tr className="border-rule border-b last:border-b-0" key={user.username}>
              <Td>
                <span className="font-medium">{user.username}</span>
                {user.username === directory.actor && <span className="text-ink-muted ml-2 text-xs">本人</span>}
              </Td>
              <Td className="whitespace-nowrap">{roleLabels[user.role]}</Td>
              <Td className="whitespace-nowrap">
                <Badge tone={user.enabled ? "confirmed" : "suppressed"} dot>
                  {user.enabled ? "已启用" : "已停用"}
                </Badge>
              </Td>
              <Td className="whitespace-nowrap">{date(user.last_login_at)}</Td>
              <Td numeric>{user.active_sessions}</Td>
              <Td>
                <div className="flex gap-1 whitespace-nowrap">
                  <Button size="sm" disabled={loading} onClick={() => open({ kind: "edit", user })}>编辑</Button>
                  <Button size="sm" variant="ghost" disabled={loading}
                    onClick={() => open({ kind: "password", user })}>重置密码</Button>
                  <Button size="sm" variant="ghost" disabled={loading || !user.active_sessions}
                    onClick={() => open({ kind: "revoke", user })}>撤销会话</Button>
                </div>
              </Td>
            </tr>
          ))}
        </DataTable>
      )}
      {matches.length > pageSize && <Pagination count={rows.length} total={matches.length}
        offset={start} limit={pageSize} hasMore={start + rows.length < matches.length}
        onChange={setOffset} />}
    </section>
  );
}

function AccountEditor({ editor, actor, onlyAdmin, cancel, saved }: {
  editor: Editor; actor: string; onlyAdmin: boolean; cancel: () => void; saved: (message: string) => void;
}) {
  const { kind } = editor;
  const user = editor.kind === "create" ? undefined : editor.user;
  const [role, setRole] = useState<AdminRole>(user?.role ?? "viewer");
  const [enabled, setEnabled] = useState(user?.enabled ?? true);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const last = onlyAdmin && user?.role === "admin" && user?.enabled === true;
  const self = user?.username === actor;
  const unchanged = kind === "edit" && user?.role === role && user?.enabled === enabled;
  const needsPassword = kind === "create" || kind === "password";

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving || unchanged) return;
    const values = new FormData(event.currentTarget);
    const username = user?.username ?? String(values.get("username")).trim();
    const password = values.get("password");
    if (needsPassword && password !== values.get("confirmation")) {
      setError("两次输入的密码不一致。");
      return;
    }
    setSaving(true);
    setError("");
    const path = base + "/" + encodeURIComponent(username);
    const revision = user?.revision;
    try {
      if (kind === "create") {
        await request(base, { method: "POST", body: { username, role, password } });
      } else if (kind === "edit") {
        await request(path, { method: "PUT", body: { revision, role, enabled } });
      } else {
        const body = kind === "password" ? { revision, password } : { revision };
        await request(path + "/" + kind, { method: "POST", body });
      }
      if (self) {
        window.location.replace("/login?next=/users");
        return;
      }
      saved(username + " · " + headings[kind] + "成功");
    } catch (err) {
      setError(accountMessage(err));
      setSaving(false);
    }
  }

  return (
    <section className="dd-card dd-section space-y-5">
      <h2>{headings[kind]}{user && " · " + user.username}</h2>
      <form className="space-y-5" method="post" onSubmit={submit} aria-busy={saving}>
        {kind === "create" && (
          <label className="block">
            登录名
            <input className={accountField} name="username" autoComplete="off" required
              autoCapitalize="none" spellCheck={false} maxLength={48} aria-describedby="username-help" />
            <span id="username-help" className="mt-1 block text-xs">
              使用字母、数字、点、短横线或下划线，以字母或数字开头，不含连续点。
            </span>
          </label>
        )}
        {(kind === "create" || kind === "edit") && (
          <div className="dd-pair">
            <label>
              角色
              <select className={accountField} value={role} disabled={last || saving}
                onChange={(e) => setRole(e.target.value as AdminRole)}>
                {roles.map((key) => <option key={key} value={key}>{roleLabels[key]}</option>)}
              </select>
            </label>
            {kind === "edit" ? (
              <label>
                账号状态
                <select className={accountField} value={enabled ? "enabled" : "disabled"}
                  disabled={last || saving} onChange={(e) => setEnabled(e.target.value === "enabled")}>
                  <option value="enabled">已启用</option>
                  <option value="disabled">已停用</option>
                </select>
              </label>
            ) : <p className="text-ink-muted self-end text-sm">{roleDescriptions[role]}</p>}
          </div>
        )}
        {needsPassword && (
          <div className="dd-pair">
            <label>
              新密码
              <input className={accountField} type="password" name="password" autoComplete="new-password"
                required minLength={12} maxLength={128} placeholder="12 至 128 个字符" />
            </label>
            <label>
              确认密码
              <input className={accountField} type="password" name="confirmation"
                autoComplete="new-password" required minLength={12} maxLength={128} />
            </label>
          </div>
        )}
        {kind === "edit" && last ? (
          <p className="text-warning text-sm">这是最后一位启用的系统管理员，请先启用另一位管理员。</p>
        ) : user && (
          <p className="text-ink-muted text-sm">
            {self ? "确认后你将退出所有设备，需重新登录。" : "确认后该账号的全部登录会话立即失效。"}
          </p>
        )}
        {error && <ErrorState title={error} />}
        <div className="flex flex-wrap gap-2">
          <Button type="submit" variant={kind === "revoke" || (kind === "edit" && !enabled) ? "danger" : "primary"}
            disabled={saving || unchanged}>
            {saving ? "提交中" : kind === "edit" ? "保存更改" : "确认" + headings[kind]}
          </Button>
          <Button type="button" disabled={saving} onClick={cancel}>取消</Button>
        </div>
      </form>
    </section>
  );
}

function AuditTable({ rows }: { rows: AccountDirectory["audit"] }) {
  return (
    <section className="dd-card dd-section space-y-4">
      <h2>账号操作记录</h2>
      <p className="text-ink-muted text-sm">按时间倒序显示最近 50 条记录。</p>
      {rows.length === 0 ? <QuietState icon="archive">暂无操作记录。</QuietState> : (
        <DataTable head={<><Th>时间</Th><Th>操作人</Th><Th>操作</Th><Th>目标账号</Th><Th>角色</Th></>}>
          {rows.map((row) => (
            <tr key={row.id} className="border-rule border-b last:border-b-0">
              <Td className="whitespace-nowrap">{date(row.at)}</Td>
              <Td>{row.actor}</Td>
              <Td>{auditLabels[row.action] ?? "账号操作"}</Td>
              <Td>{row.target}</Td>
              <Td>{roleLabels[row.detail as AdminRole] ?? "—"}</Td>
            </tr>
          ))}
        </DataTable>
      )}
    </section>
  );
}
