import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { TenantBadge } from "@/components/TenantBadge";
import { Providers, writeTenantCookie } from "@/lib/providers";
import { TENANT_COOKIE_NAME } from "@/lib/hints";

/**
 * 租户切换：**控件只在真的能切时出现，且点了真的写 cookie**。
 *
 * 这里证的不是"代理怎么校验 cookie"（那在 api-proxy.test.ts，服务端判据），
 * 而是浏览器这一侧的两件事：
 *  1. 单租户模式下**不给**控件——给一个点了不生效的开关比不给更糟；
 *  2. 可切模式下列出的是服务端给的清单，点下去把值写进 `dd_web_tenant`。
 * 少了第 2 条，"切了没反应"会以最坏的形式出现：界面显示已切换、请求还在旧租户。
 */

function readCookie(name: string): string | null {
  for (const part of document.cookie.split(";")) {
    const eq = part.indexOf("=");
    if (eq < 0) continue;
    if (part.slice(0, eq).trim() === name) {
      return decodeURIComponent(part.slice(eq + 1).trim());
    }
  }
  return null;
}

describe("TenantBadge：单租户模式不给控件", () => {
  it("没有允许清单时只展示租户名，不出现下拉", () => {
    render(
      <Providers tenant="tenant-demo" tenants={[]}>
        <TenantBadge />
      </Providers>,
    );
    expect(screen.getByTestId("tenant-badge")).toHaveTextContent("tenant-demo");
    expect(screen.queryByTestId("tenant-menu")).not.toBeInTheDocument();
    // 徽标是 span（纯展示），不是 button（可点）。
    expect(screen.getByTestId("tenant-badge").tagName).toBe("SPAN");
  });
});

describe("TenantBadge：可切模式给出清单并写入 cookie", () => {
  const ALLOWED = ["tenant-demo", "tenant-alt"];

  it("列出允许清单里的每一个租户，并标出服务端默认", async () => {
    const user = userEvent.setup();
    render(
      <Providers tenant="tenant-demo" tenants={ALLOWED}>
        <TenantBadge />
      </Providers>,
    );

    await user.click(screen.getByTestId("tenant-badge"));
    const options = screen.getAllByTestId("tenant-option");
    expect(options.map((o) => o.getAttribute("data-tenant"))).toEqual(ALLOWED);
    // "默认"这个标记必须落在服务端默认租户那一项上
    expect(options[0]).toHaveTextContent("默认");
    expect(options[1]).not.toHaveTextContent("默认");
  });

  it("点另一项：写 cookie、徽标跟随、菜单收起", async () => {
    const user = userEvent.setup();
    render(
      <Providers tenant="tenant-demo" tenants={ALLOWED}>
        <TenantBadge />
      </Providers>,
    );

    await user.click(screen.getByTestId("tenant-badge"));
    await user.click(screen.getByText("tenant-alt"));

    // cookie 真的写进了浏览器（代理就是读它选租户的）
    await waitFor(() => expect(readCookie(TENANT_COOKIE_NAME)).toBe("tenant-alt"));
    // 徽标跟着变，并标注"已切换"——界面必须指向**真正生效**的那个
    expect(screen.getByTestId("tenant-badge")).toHaveTextContent("tenant-alt");
    expect(screen.getByTestId("tenant-badge")).toHaveTextContent("已切换");
    expect(screen.queryByTestId("tenant-menu")).not.toBeInTheDocument();
  });

  it("Esc 收起菜单（否则菜单会挡住徽标、点不动）", async () => {
    const user = userEvent.setup();
    render(
      <Providers tenant="tenant-demo" tenants={ALLOWED}>
        <TenantBadge />
      </Providers>,
    );
    await user.click(screen.getByTestId("tenant-badge"));
    expect(screen.getByTestId("tenant-menu")).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(screen.queryByTestId("tenant-menu")).not.toBeInTheDocument();
  });
});

describe("writeTenantCookie：属性决定了它在本地能不能用", () => {
  it("path=/ 且不带 Secure —— 本机 http 下也生效", () => {
    // `Secure` 在 http 的本地开发里会让浏览器**静默丢弃**这个 cookie，
    // 表现就是"点了没反应"。这条把属性钉住。
    document.cookie = `${TENANT_COOKIE_NAME}=; path=/; expires=Thu, 01 Jan 1970 00:00:00 GMT`;
    writeTenantCookie(TENANT_COOKIE_NAME, "tenant-alt");
    expect(readCookie(TENANT_COOKIE_NAME)).toBe("tenant-alt");
  });

  it("对含特殊字符的租户名做编码（解码后必须还原）", () => {
    document.cookie = `${TENANT_COOKIE_NAME}=; path=/; expires=Thu, 01 Jan 1970 00:00:00 GMT`;
    writeTenantCookie(TENANT_COOKIE_NAME, "tenant a/b");
    expect(readCookie(TENANT_COOKIE_NAME)).toBe("tenant a/b");
  });
});
