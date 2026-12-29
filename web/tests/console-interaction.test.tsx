import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AppShell } from "@/components/AppShell";
import { Providers } from "@/lib/providers";

const route = vi.hoisted(() => ({ pending: false }));
vi.mock("next/navigation", () => ({ usePathname: () => "/" }));
vi.mock("next/link", () => ({ default: "a", useLinkStatus: () => route }));
vi.mock("@/components/HealthBadge", () => ({ HealthBadge: () => null }));
vi.mock("@/components/FleetSummary", () => ({ WarningBadge: () => null }));
vi.mock("@/components/AdminGate", () => ({
  useSiteSession: () => ({ data: { enabled: false } }),
  AdminGate: ({ children }: { children: React.ReactNode }) => children,
}));

const consolePage = () => (
  <Providers tenant="demo" tenants={["demo", "secondary"]}>
    <AppShell>工作区</AppShell>
  </Providers>
);

afterEach(() => {
  route.pending = false;
  document.documentElement.classList.remove("dark");
});

describe("控制台交互", () => {
  it("浏览器拒绝读取存储和 cookie 时，仍可收起导航并切换主题", ({ onTestFinished }) => {
    const denied = () => { throw new DOMException("denied", "SecurityError"); };
    const read = vi.spyOn(Storage.prototype, "getItem").mockImplementation(denied);
    const write = vi.spyOn(Storage.prototype, "setItem").mockImplementation(denied);
    const cookie = vi.spyOn(document, "cookie", "get").mockImplementation(denied);
    onTestFinished(() => {
      read.mockRestore();
      write.mockRestore();
      cookie.mockRestore();
    });
    render(consolePage());
    expect(screen.getByText("工作区")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "收起导航" }));
    expect(screen.getByRole("button", { name: "展开导航" })).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(screen.getByRole("button", { name: /主题：深色/ }));
    expect(screen.getByRole("button", { name: /主题：跟随系统/ })).toBeInTheDocument();
  });

  it("侧栏允许独立滚动，路由等待期间反馈打开状态并保留链接", () => {
    const { rerender } = render(consolePage());
    const link = screen.getByRole("link", { name: "设备" });
    expect(link.closest("aside")).toHaveAttribute("data-lenis-prevent");
    expect(link).toHaveAttribute("href", "/devices");
    route.pending = true;
    rerender(consolePage());
    expect(link).toHaveTextContent("正在打开");
    route.pending = false;
    rerender(consolePage());
    expect(link).toHaveTextContent("设备");
  });
});
