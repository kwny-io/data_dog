"use client";

import Link from "next/link";
import { useEffect, useState, type ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { request } from "@/lib/api/client";
import { ConsoleIcon } from "./ConsoleIcon";

const labels = {
  admin: "系统管理员", device: "设备管理员", dispatcher: "值班人员",
  technician: "维修工程师", reviewer: "复检人员", viewer: "管理人员",
};

type SiteSession = {
  enabled: boolean;
  authenticated: boolean;
  pages: string[];
  username?: string;
  role?: keyof typeof labels;
};

export function useSiteSession() {
  return useQuery({
    queryKey: ["site-session"],
    queryFn: ({ signal }) => request<SiteSession>("/v1/admin/session", { signal, timeoutMs: 6000 }),
    retry: false,
    staleTime: 15000,
    refetchInterval: 30000,
    refetchOnWindowFocus: "always",
  });
}

export function AccountControl({ account }: { account: SiteSession }) {
  const client = useQueryClient();
  const [exiting, setExiting] = useState(false);
  const [failed, setFailed] = useState(false);
  async function leave() {
    setExiting(true);
    try {
      await request("/v1/admin/logout", { method: "POST" });
      client.clear();
      window.location.replace("/login");
    } catch {
      setFailed(true);
      setExiting(false);
    }
  }
  return (
    <div className="dd-account">
      <span className="dd-avatar" aria-hidden="true">{account.username?.slice(0, 1).toUpperCase()}</span>
      <span className="dd-identity" title={account.username}>
        <b>{account.username}</b>
        <small>{account.role && labels[account.role]}</small>
      </span>
      <button type="button" onClick={leave} disabled={exiting} aria-label="退出登录" title={failed ? "重试退出" : "退出登录"}>
        {exiting ? "…" : failed ? "重试" : <ConsoleIcon name="exit" size={17} />}
      </button>
    </div>
  );
}

export function AdminGate({ page, path, session, children }: {
  page?: string;
  path: string;
  session: ReturnType<typeof useSiteSession>;
  children: ReactNode;
}) {
  const { data, isPending, isError, refetch } = session;
  const login = path === "/login";
  const needsLogin = data?.enabled && !data.authenticated && !login;
  useEffect(() => {
    if (login && data?.authenticated) window.location.replace("/");
    if (needsLogin) {
      const dest = path + window.location.search + window.location.hash;
      window.location.replace("/login?next=" + encodeURIComponent(dest));
    }
  }, [needsLogin, path, login, data?.authenticated]);

  if (needsLogin || isPending) {
    return <p className="text-sm text-ink-muted" role="status">正在核对本站账号…</p>;
  }
  if (!page && !login) return children;
  if (isError || !data) {
    return <section className="dd-card dd-section space-y-4">
      <h1>暂时无法读取管理服务</h1>
      <p className="text-sm text-ink-muted">请检查后端 API、站点配置和控制台是否已同步更新。</p>
      <div className="dd-actions"><button onClick={() => refetch()}>重新连接</button></div>
    </section>;
  }
  if (!data.enabled) {
    return <section className="dd-card dd-section dd-admin-intro">
      <div className="dd-intro-heading">
        <div className="dd-admin-mark"><ConsoleIcon name="settings" size={24} /></div>
        <h1>启用本站管理</h1>
        <p>创建首个管理员后，即可分配权限、监控运行状态并管理备份。</p>
      </div>
      <ol>
        <li><b>打开初始化工具</b>在启动台所在电脑的项目目录中，双击 <code>admin-setup.cmd</code>。</li>
        <li><b>创建管理员</b>按提示输入登录名和密码。请勿把密码写入项目文件。</li>
        <li><b>重启后端 API</b>等待业务任务结束后，用启动台重新启动后端，再回到这里登录。</li>
      </ol>
      <p>独立部署请按管理端部署说明配置站点和账号目录。登录后，本站账号权限将同时用于业务操作。</p>
      <div className="dd-actions">
        <button className="dd-primary" onClick={() => refetch()}>重新检查</button>
        <Link href="/">返回仪表盘</Link>
      </div>
    </section>;
  }
  if (page && !data.pages.includes(page)) {
    return <section className="dd-card dd-section space-y-4">
      <h1>需要其他权限</h1>
      <p className="text-sm text-ink-muted">当前账号无权查看此页面，请联系本站管理员。</p>
      <div className="dd-actions"><Link href="/">返回仪表盘</Link></div>
    </section>;
  }
  return children;
}
