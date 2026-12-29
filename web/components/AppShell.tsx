"use client";

import Link, { useLinkStatus } from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { ThemeToggle } from "@/components/ThemeToggle";
import { TechToggle } from "@/components/TechToggle";
import { TenantBadge } from "@/components/TenantBadge";
import { HealthBadge } from "@/components/HealthBadge";
import { WarningBadge } from "@/components/FleetSummary";
import { Logo } from "@/components/Logo";
import { ConsoleIcon, type IconName } from "./ConsoleIcon";
import { AccountControl, AdminGate, useSiteSession } from "./AdminGate";

const groups = [
  {
    label: "工作空间",
    items: [
      ["/", "仪表盘", "overview"],
      ["/investigate", "调查台", "search"],
      ["/alerts", "告警", "alert"],
      ["/notifications", "通知中心", "inbox"],
    ],
  },
  {
    label: "设备运维",
    items: [
      ["/devices", "设备", "device"],
      ["/single-trial", "单机联调", "trial"],
      ["/monitor", "监测", "monitor"],
      ["/maintenance", "维修", "repair"],
      ["/assets", "档案", "archive"],
    ],
  },
  {
    label: "分析工具",
    items: [
      ["/operators", "算子", "code"],
      ["/evals", "评估", "chart"],
    ],
  },
] as const;
const adminGroups = [
  { label: "站点管理", items: [
    ["/settings", "系统设置", "settings"],
    ["/users", "用户管理", "users"],
    ["/operations", "系统运维", "server"],
    ["/data", "数据管理", "database"],
  ] },
  { label: "记录与发布", items: [
    ["/audit", "操作日志", "log"],
    ["/reports", "报表中心", "chart"],
    ["/versions", "版本管理", "version"],
  ] },
] as const;
const adminPages = adminGroups.flatMap((group) => [...group.items]);
const pages = [...groups.flatMap((group) => [...group.items]), ...adminPages];

function NavItem({ icon, label }: { icon: IconName; label: string }) {
  const { pending } = useLinkStatus();
  return (
    <>
      <ConsoleIcon name={pending ? "time" : icon} size={19} />
      <span>{pending ? "正在打开…" : label}</span>
    </>
  );
}

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const session = useSiteSession();
  const { data: account } = session;
  const adminPage = adminPages.find(([href]) => pathname === href)?.[0].slice(1);
  const canView = (href: string) => !account?.authenticated || account.pages.includes(href.slice(1));
  const entry = adminPages.find(([href]) => canView(href))?.[0];
  const selectedGroups = adminPage ? adminGroups : groups;
  const [compact, setCompact] = useState(false);
  const current = pages.find(
    ([href]) => pathname === href || pathname.startsWith(href + "/"),
  );
  const primaryNav = useRef<HTMLElement>(null);
  useEffect(() => {
    const nav = primaryNav.current;
    if (!nav || adminPage) return;
    function revealCurrentLink() {
      if (!nav || nav.scrollWidth <= nav.clientWidth) return;
      const link = nav.querySelector<HTMLElement>('[aria-current="page"]');
      if (!link) return;
      const item = link.getBoundingClientRect();
      const box = nav.getBoundingClientRect();
      if (item.left < box.left + 12 || item.right > box.right - 12) {
        nav.scrollLeft += item.left - box.left - (box.width - item.width) / 2;
      }
    }
    revealCurrentLink();
    window.addEventListener("resize", revealCurrentLink);
    return () => window.removeEventListener("resize", revealCurrentLink);
  }, [adminPage, pathname]);
  if (pathname === "/login") {
    return (
      <div className="dd-shell dd-sign-in">
        <header className="dd-bar">
          <Link href="/" aria-label="遥测故障调查台" className="dd-brand"><Logo /></Link>
          <div className="dd-tools"><HealthBadge /><ThemeToggle /></div>
        </header>
        <main className="dd-main">
          <AdminGate session={session} path={pathname}>{children}</AdminGate>
        </main>
      </div>
    );
  }
  return (
    <div className="dd-shell" data-compact={compact} data-workspace={adminPage ? "admin" : "business"}>
      <aside className="dd-side" data-lenis-prevent>
        <Link href="/" aria-label="遥测故障调查台" className="dd-brand">
          <Logo />
        </Link>
        <nav ref={primaryNav} aria-label="主导航">
          {selectedGroups.map((group) => (
            (!adminPage || group.items.some(([href]) => canView(href))) &&
            <div key={group.label} className="dd-group">
              <p>{group.label}</p>
              {group.items.map(([href, label, icon]) => (!adminPage || canView(href)) && (
                <Link
                  key={href}
                  href={href}
                  title={label}
                  aria-label={label}
                  aria-current={current?.[0] === href ? "page" : undefined}
                >
                  <NavItem icon={icon} label={label} />
                </Link>
              ))}
            </div>
          ))}
          {(adminPage || entry) && <div className="dd-group dd-switch">
            <Link href={adminPage ? "/" : entry!} title={adminPage ? "返回业务控制台" : "管理中心"}
              aria-label={adminPage ? "返回业务控制台" : "管理中心"}>
              <NavItem icon={adminPage ? "overview" : "settings"} label={adminPage ? "业务控制台" : "管理中心"} />
              <ConsoleIcon name="next" size={15} />
            </Link>
          </div>}
        </nav>
        {account?.authenticated && <AccountControl account={account} />}
      </aside>
      <header className="dd-bar">
        <div className="dd-crumb">
          <button
            className="dd-collapse"
            type="button"
            onClick={() => setCompact(!compact)}
            aria-expanded={!compact}
            aria-label={compact ? "展开导航" : "收起导航"}
            title={compact ? "展开导航" : "收起导航"}
          >
            <ConsoleIcon name="panel" size={19} />
          </button>
          <span>{adminPage ? "管理中心" : "业务控制台"}</span>
          <ConsoleIcon name="next" size={14} />
          <b>{current?.[1]}</b>
        </div>
        <div className="dd-tools">
          <HealthBadge />
          {account && (!account.enabled || account.authenticated) ? <WarningBadge /> : null}
          <div className="dd-tech">
            <TechToggle />
          </div>
          <ThemeToggle />
          <div className="dd-tenant">
            <ConsoleIcon name="server" size={15} />
            <TenantBadge />
          </div>
        </div>
      </header>
      <main className="dd-main">
        <AdminGate session={session} page={adminPage} path={pathname}>{children}</AdminGate>
      </main>
      <footer className="dd-font-notice">
        本控制台使用{" "}
        <a
          href="/fonts/HarmonyOS-LICENSE.txt"
          target="_blank"
          rel="noopener noreferrer"
        >
          HarmonyOS Sans
        </a>
        、
        <a href="/fonts/Barlow-LICENSE.txt" target="_blank" rel="noopener noreferrer">
          Barlow
        </a>{" "}
        和{" "}
        <a href="/fonts/IBMPlex-LICENSE.txt" target="_blank" rel="noopener noreferrer">
          IBM Plex
        </a>{" "}
        字体
      </footer>
    </div>
  );
}
