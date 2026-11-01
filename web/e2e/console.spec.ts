import { expect, test, type Page } from "@playwright/test";

import {
  ALLOWED_TENANT,
  BASE_URL,
  DISALLOWED_TENANT,
  SERVER_TENANT,
  TENANT_COOKIE,
  UPSTREAM_KEY,
} from "./env";

/**
 * 控制台外壳：**服务端代理** 与 **凭据不进浏览器** 的真浏览器证明。
 *
 * jsdom 单测里 `app/api/dd/[...path]/route.ts` 从未被执行——它们用 msw 直接喂响应。
 * 这组测试才真的把"浏览器 → 同源 /api/dd → 服务端代理 → 上游"走了一遍。
 */

/** devmock 的"我是谁"探针（真实后端没有这个端点，见 devmock/mock-backend.mjs）。 */
type WhoAmI = {
  status: number;
  body: {
    ok?: boolean;
    tenant?: string | null;
    api_key_present?: boolean;
    cookie_forwarded?: boolean;
    error?: string;
  };
};

/** 用**页面自己的** fetch 打代理，从而带上浏览器的 cookie jar（这才是真实路径）。 */
async function whoami(page: Page): Promise<WhoAmI> {
  return page.evaluate(async () => {
    const res = await fetch("/api/dd/v1/whoami");
    return { status: res.status, body: await res.json() };
  });
}

/**
 * 租户徽标的**稳定钩子**（`data-testid`）。
 *
 * 以前这里是一整句中文 title 文案，于是"改文案"= "测试红"：本轮把徽标从
 * 无条件"浏览器无法切换"改成按模式如实说明（单租户 / DD_WEB_TENANTS 白名单），
 * 两处断言当场找不到元素。定位器绑文案是错的——**用 testid 定位，用文案断言**。
 */
const TENANT_BADGE = "tenant-badge";
/** 下拉菜单与选项的稳定钩子。同样用 testid 定位——选项文案里带租户名，
 *  绑文案会让"改个显示"变成"测试红"。 */
const TENANT_MENU = "tenant-menu";
const TENANT_OPTION = "tenant-option";

test.describe("控制台外壳：服务端代理 / 凭据 / 租户", () => {
  test("页面加载后 /readyz 经服务端代理返回「就绪」，租户徽标显示服务端租户", async ({
    page,
  }) => {
    await page.goto("/");
    // HealthBadge 的 title 由 /readyz 响应决定；它出现即证明代理链路真的通了
    // （浏览器不带任何凭据，密钥在服务端被加上）。
    await expect(page.getByTitle(/服务就绪/)).toBeVisible();
    await expect(page.getByTestId(TENANT_BADGE)).toContainText(SERVER_TENANT);
  });

  test("上游密钥只由服务端附加：浏览器请求不带它，客户端脚本里也没有它", async ({
    page,
  }) => {
    const withApiKey: string[] = [];
    page.on("request", (req) => {
      if (req.url().includes("/api/dd/") && req.headers()["x-api-key"])
        withApiKey.push(req.url());
    });

    await page.goto("/");
    await expect(page.getByTitle(/服务就绪/)).toBeVisible();

    // 服务端确实把密钥加上去了（探针只回布尔，永不回密钥本身）。
    const info = await whoami(page);
    expect(info.body.api_key_present).toBe(true);
    // 并且没有把浏览器 cookie 原样透传上游——代理的请求头是允许清单，不是转发。
    expect(info.body.cookie_forwarded).toBe(false);

    // 浏览器自己发出的请求里没有任何凭据。
    expect(withApiKey).toEqual([]);

    // 客户端脚本里也不该有它：Next 会把 NEXT_PUBLIC_* 内联进包，
    // 凭据一旦走那条路，谁打开 devtools 都能读到。这条断言就是那个护栏。
    const scriptSrcs = await page.evaluate(() =>
      Array.from(document.querySelectorAll<HTMLScriptElement>("script[src]"))
        .map((el) => el.src)
        .filter((s) => s.startsWith(window.location.origin)),
    );
    expect(scriptSrcs.length).toBeGreaterThan(0);
    for (const src of scriptSrcs) {
      const res = await page.request.get(src);
      expect(res.status()).toBe(200);
      expect(await res.text()).not.toContain(UPSTREAM_KEY);
    }
  });

  test("租户 cookie 只在 DD_WEB_TENANTS 允许清单内生效，清单外 403 失败关闭", async ({
    page,
    context,
  }) => {
    await page.goto("/");
    await expect(page.getByTitle(/服务就绪/)).toBeVisible();

    // 默认：服务端租户。
    expect((await whoami(page)).body.tenant).toBe(SERVER_TENANT);

    // 清单内的 cookie → 上游真的换了 X-Tenant-Id。这条只有在真浏览器里成立：
    // cookie 由浏览器发出、由代理读取，jsdom 测不到这一段。
    await context.addCookies([
      { name: TENANT_COOKIE, value: ALLOWED_TENANT, url: BASE_URL },
    ]);
    expect((await whoami(page)).body.tenant).toBe(ALLOWED_TENANT);

    // 徽标必须跟着**真实生效**的租户走。早先这里断言的是"徽标仍显示服务端租户"——
    // 那在配了允许清单时就是**错的**：数据已经走 tenant-alt，界面却写 tenant-demo，
    // 空态文案会把操作员指向一个根本不会有数据的租户。断言改成跟随 cookie。
    //
    // 这里要**刷新一次**再断言：cookie 是这段测试从外部塞进来的（不是点下拉写的），
    // 而 React 不会因为 `document.cookie` 变了就重新渲染——SSR 早按无 cookie 渲染完了。
    // 用户真正会遇到的是"带着 cookie 打开/刷新页面"，那才是这条要证明的路径。
    await page.reload();
    await expect(page.getByTestId(TENANT_BADGE)).toContainText(ALLOWED_TENANT);

    // 清单外 → 403，失败关闭（不是静默回落到默认租户）。
    await context.addCookies([
      { name: TENANT_COOKIE, value: DISALLOWED_TENANT, url: BASE_URL },
    ]);
    const denied = await whoami(page);
    expect(denied.status).toBe(403);
    expect(denied.body.error).toBe("denied");
  });

  test("顶栏租户下拉：点一下真的换租户，上游 X-Tenant-Id 跟着变", async ({ page }) => {
    await page.goto("/");
    await expect(page.getByTitle(/服务就绪/)).toBeVisible();

    // 初始 = 服务端默认（无 cookie）
    expect((await whoami(page)).body.tenant).toBe(SERVER_TENANT);
    await expect(page.getByTestId(TENANT_BADGE)).toContainText(SERVER_TENANT);

    // 打开下拉，只有允许清单里的项
    await page.getByTestId(TENANT_BADGE).click();
    const menu = page.getByTestId(TENANT_MENU);
    await expect(menu).toBeVisible();
    const options = menu.getByTestId(TENANT_OPTION);
    await expect(options).toHaveCount(2);
    // 清单外的租户不该出现在选项里（列出来就等于给操作员准备一个 403）
    await expect(menu).not.toContainText(DISALLOWED_TENANT);

    // 点另一项 → cookie 写入 → 上游真的换了租户
    await menu.getByText(ALLOWED_TENANT).click();
    await expect(menu).toBeHidden();
    await expect(page.getByTestId(TENANT_BADGE)).toContainText(ALLOWED_TENANT);
    expect((await whoami(page)).body.tenant).toBe(ALLOWED_TENANT);

    // cookie 落在浏览器里，刷新后仍然生效（持久化，不是一次性状态）
    await page.reload();
    await expect(page.getByTestId(TENANT_BADGE)).toContainText(ALLOWED_TENANT);
    expect((await whoami(page)).body.tenant).toBe(ALLOWED_TENANT);

    // 切回默认：cookie 仍指向某个合法租户，但界面要如实标出"已切换"的消失
    await page.getByTestId(TENANT_BADGE).click();
    await page.getByTestId(TENANT_MENU).getByText(SERVER_TENANT).click();
    await expect(page.getByTestId(TENANT_BADGE)).not.toContainText("已切换");
    expect((await whoami(page)).body.tenant).toBe(SERVER_TENANT);
  });

  test("代理不是开放中继：非白名单路径一律 404", async ({ page }) => {
    await page.goto("/");
    for (const path of ["/api/dd/etc/passwd", "/api/dd/"]) {
      const res = await page.request.get(path);
      expect(res.status(), path).toBe(404);
    }
  });
});
