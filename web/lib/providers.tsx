"use client";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";

import { TENANT_COOKIE_NAME } from "@/lib/hints";

// ------------------------------------------------------------- query client

function makeQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        refetchOnWindowFocus: false,
        // Never retry a mutation automatically: the investigative POST is
        // expensive and must be operator-initiated.
        retry: false,
      },
      mutations: { retry: false },
    },
  });
}

let browserClient: QueryClient | undefined;

export function Providers({
  children,
  tenant,
  tenants = [],
  effectiveTenant: serverEffective,
}: {
  children: React.ReactNode;
  /** 服务端默认租户（`DD_WEB_TENANT`）。 */
  tenant: string;
  /** `DD_WEB_TENANTS` 允许清单。非空时浏览器可用 `dd_web_tenant` cookie **在清单内**选租户
   *  （由代理执行）；界面必须跟着显示真实生效的那个，否则会指向错的租户。 */
  tenants?: string[];
  /** 服务端按 cookie 解析出的**生效租户**（`resolveIdentity`，与代理同源）。
   *  给了就用它做初值：整页刷新不会先闪一下服务端默认值，脚本禁用时也指得对。
   *  没给（单测里常见）则从 `tenant` 起算。 */
  effectiveTenant?: string;
}) {
  const client = useMemo(() => {
    if (typeof window === "undefined") return makeQueryClient();
    browserClient ??= makeQueryClient();
    return browserClient;
  }, []);

  const [effective, setEffective] = useState(serverEffective ?? tenant);

  const switchTenant = useCallback(
    (next: string) => {
      // 只认清单内的值。控件本身只渲染清单里的项，这里再挡一次是因为
      // "能写 cookie 的地方"必须比"能显示的地方"更严——写进一个清单外的值
      // 会让之后每个请求都被代理 403，而界面看上去只是"没数据"。
      if (!tenants.includes(next)) return;
      writeTenantCookie(TENANT_COOKIE_NAME, next);
      setEffective(next);
      // 缓存的查询键里没有租户，换租户后不重取就会一直显示上一个租户的数据。
      // 这正是"界面指向错租户"的另一种形态，且更难发现（有数据、只是别人的）。
      void client.invalidateQueries();
    },
    [client, tenants],
  );

  const tenantValue = useMemo(
    () => ({
      tenant: effective,
      serverTenant: tenant,
      selectable: tenants.length > 0,
      allowed: tenants,
      switchTenant,
    }),
    [effective, tenant, tenants, switchTenant],
  );

  return (
    <QueryClientProvider client={client}>
      <ThemeProvider>
        <TenantContext.Provider value={tenantValue}>{children}</TenantContext.Provider>
      </ThemeProvider>
    </QueryClientProvider>
  );
}

// ------------------------------------------------------------------- theme

type Theme = "light" | "dark" | "system";

interface ThemeCtx {
  theme: Theme;
  resolved: "light" | "dark";
  setTheme: (t: Theme) => void;
}

const ThemeContext = createContext<ThemeCtx | null>(null);

const THEME_KEY = "dd-theme";

function readStoredTheme(): Theme {
  if (typeof window === "undefined") return "system";
  const v = window.localStorage.getItem(THEME_KEY);
  return v === "light" || v === "dark" || v === "system" ? v : "system";
}

function systemPrefersDark(): boolean {
  if (typeof window === "undefined") return false;
  return window.matchMedia("(prefers-color-scheme: dark)").matches;
}

export function ThemeProvider({ children }: { children: React.ReactNode }) {
  const [theme, setThemeState] = useState<Theme>(readStoredTheme);
  const [systemDark, setSystemDark] = useState<boolean>(systemPrefersDark);

  useEffect(() => {
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const onChange = (e: MediaQueryListEvent) => setSystemDark(e.matches);
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);

  const resolved: "light" | "dark" = theme === "system" ? (systemDark ? "dark" : "light") : theme;

  useEffect(() => {
    const root = document.documentElement;
    root.classList.toggle("dark", resolved === "dark");
  }, [resolved]);

  const setTheme = useCallback((t: Theme) => {
    setThemeState(t);
    try {
      window.localStorage.setItem(THEME_KEY, t);
    } catch {
      /* storage may be unavailable; theme still applies for the session */
    }
  }, []);

  const value = useMemo(() => ({ theme, resolved, setTheme }), [theme, resolved, setTheme]);
  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
}

export function useTheme(): ThemeCtx {
  const ctx = useContext(ThemeContext);
  if (!ctx) throw new Error("useTheme must be used within ThemeProvider");
  return ctx;
}

/** Inline script to set the theme class before first paint (no flash). */
export const themeInitScript = `(function(){try{var t=localStorage.getItem("${THEME_KEY}")||"system";var d=t==="dark"||(t==="system"&&matchMedia("(prefers-color-scheme: dark)").matches);document.documentElement.classList.toggle("dark",d);}catch(e){}})();`;

// ------------------------------------------------------------- 租户选择
//
// 这里的"切换"**不是**浏览器改请求头——`app/api/dd` 会丢弃浏览器发来的
// `X-Tenant-Id`（单密钥模式下那正是冒充入口）。切换只做一件事：写
// `dd_web_tenant` cookie。下一跳由**服务端代理**照允许清单校验它、选出真正的
// 租户，再附到上游请求上。所以开关的权限上限完全由服务端配置决定，
// 浏览器拿不到比清单更多的东西；清单为空时这里根本不渲染控件。
//
// 早先这里一度是纯只读的（"浏览器改不了租户"），那在**没配清单**时是对的，
// 但在配了 `DD_WEB_TENANTS` 的部署里就变成了错误陈述：代理明明按 cookie 选租户，
// 界面却写"改不了"。两种模式必须分开说。

interface TenantCtx {
  /** **代理真实生效**的租户（cookie 在可选项内时为它，否则为服务端默认）。展示用。 */
  tenant: string;
  /** 服务端默认租户（`DD_WEB_TENANT`）。 */
  serverTenant: string;
  /** 是否开了租户选择（当前请求方有 ≥1 个可选项）。 */
  selectable: boolean;
  /** 当前请求方**可以选**的租户清单（已按用户授权收敛）。 */
  allowed: string[];
  /** 切到某个租户。写 cookie 并让所有已缓存的查询按新租户重取。 */
  switchTenant: (next: string) => void;
}

const TenantContext = createContext<TenantCtx | null>(null);

export function useTenant(): TenantCtx {
  const ctx = useContext(TenantContext);
  if (!ctx) throw new Error("useTenant must be used within Providers");
  return ctx;
}

/**
 * 写租户 cookie。
 *
 * 不带 `HttpOnly`（浏览器要读它来显示当前租户）、不带 `Secure`（本机 dev 走 http，
 * 带上会让 cookie 静默失效——那种"点了没反应"比报错更难查）。
 * `SameSite=Lax`：这是选择，不是凭据，跨站携带没有意义。
 * `path=/`：代理读的是这个 cookie，限定路径会让某些请求读不到。
 */
export function writeTenantCookie(name: string, tenant: string): void {
  document.cookie = `${name}=${encodeURIComponent(tenant)}; path=/; SameSite=Lax`;
}
