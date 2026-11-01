import type { Metadata } from "next";
import { headers } from "next/headers";

import { Providers, themeInitScript } from "@/lib/providers";
import { resolveIdentity, resolveProxyConfig, selectableTenants } from "@/lib/api/proxy";
import { techInitScript } from "@/lib/tech-fields";
import { siteOrigin } from "@/lib/site";
import { SmoothScroll } from "@/lib/smooth-scroll";
import { AppShell } from "@/components/AppShell";
import { ConsoleBackground } from "@/components/ConsoleBackground";

import "./globals.css";

// 每个请求都重新渲染：根布局要读**服务端**环境变量（DD_WEB_TENANT）来决定展示的租户。
// 若被构建期静态化，租户会被烤进 HTML —— 改了环境变量却看不到变化，是那种"不报错但
// 行为不对"的故障。控制台本来就是内部实时工具，SSR 的代价可以接受。
export const dynamic = "force-dynamic";

/* Fonts are declared with @font-face in globals.css and served from
 * public/fonts — see the comment there for why we self-host. */

const TITLE = "遥测故障调查台";
const DESCRIPTION = "机器狗遥测异常候选调查控制台——结论挂证据，状态可追溯。";

export const metadata: Metadata = {
  // metadataBase is what turns every relative URL below (canonical, og:url,
  // og:image) into an absolute one. Without it Next falls back to a localhost
  // origin at build time, and share cards go out pointing at the wrong host.
  metadataBase: new URL(siteOrigin()),
  title: { default: TITLE, template: `%s · ${TITLE}` },
  description: DESCRIPTION,
  applicationName: TITLE,
  // Internal operations console: it should not be indexed or crawled.
  robots: { index: false, follow: false },
  alternates: { canonical: "/" },
  openGraph: {
    type: "website",
    siteName: TITLE,
    title: TITLE,
    description: DESCRIPTION,
    url: siteOrigin(),
    locale: "zh_CN",
  },
  twitter: {
    card: "summary",
    title: TITLE,
    description: DESCRIPTION,
  },
};

export default async function RootLayout({ children }: { children: React.ReactNode }) {
  // 租户在**服务端**解析（DD_WEB_TENANT）；开了 DD_WEB_TENANTS 允许清单后，
  // 浏览器可用 cookie 在清单内选择租户（由代理执行并校验）。两个值都传给客户端：
  // 默认值用于 SSR，可选项用于算出**真实生效**的租户来展示与提供切换。
  //
  // 可选项按 `selectableTenants` 算，而不是直接抛全局清单：开了可信反代身份后，
  // 真正上限是"用户授权清单 ∩ 允许清单"，界面列出别的等于给操作员准备 403。
  const cfg = resolveProxyConfig();
  const h = await headers();
  const tenants = selectableTenants(h, cfg);
  const { tenant } = cfg;
  // 服务端就把**生效租户**算好，而不是让客户端挂载后再读 cookie 纠正：
  // 后者会让整页刷新先渲染服务端默认值、再跳成真实值——切换租户后刷新时
  // 看到的正是那一闪，且脚本禁用的环境下徽标会一直指着错的租户。
  // 判据与代理同源（`resolveIdentity`），所以界面显示的就是上游真正收到的。
  const identity = resolveIdentity(h, cfg);
  const effective = identity.ok ? identity.tenant : tenant;
  return (
    <html lang="zh-CN" suppressHydrationWarning>
      <head>
        {/* set the dark class before first paint to avoid a flash */}
        <script dangerouslySetInnerHTML={{ __html: themeInitScript }} />
        {/* mark the raw-value flag before first paint, same reason */}
        <script dangerouslySetInnerHTML={{ __html: techInitScript }} />
      </head>
      <body className="min-h-dvh antialiased">
        <ConsoleBackground />
        <SmoothScroll />
        <Providers tenant={tenant} tenants={tenants} effectiveTenant={effective}>
          <AppShell>{children}</AppShell>
        </Providers>
      </body>
    </html>
  );
}
