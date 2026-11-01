"use client";

import clsx from "clsx";
import { useEffect, useRef, useState } from "react";

import { useTenant } from "@/lib/providers";

/**
 * 租户徽标 / 切换器。
 *
 * 两种模式如实分开说，这是这个组件存在的理由：
 *
 *  - **单租户**（未配 `DD_WEB_TENANTS`）：代理完全不看 `dd_web_tenant`，租户由
 *    服务端决定。这里只展示，不给控件——给一个点了不生效的开关比不给更糟。
 *  - **可切**（配了允许清单）：代理按 cookie 在清单内选租户。这里是一个真的
 *    下拉：选中即写 cookie，下一跳由**服务端代理**校验并生效。
 *
 * 早先这个组件无条件写"浏览器无法切换"，在配了清单的部署里就是错误陈述——
 * 数据走的是 tenant-alt、界面写着 tenant-demo，由真后端 e2e 腿抓到的。
 *
 * 选项来自 `useTenant().allowed`，那是服务端按"用户授权 ∩ 允许清单"算出的结果，
 * 不是全局白名单的副本——否则开了可信反代身份时，点清单外的项只会撞 403。
 */
export function TenantBadge() {
  const { tenant, serverTenant, selectable, allowed, switchTenant } = useTenant();
  const [open, setOpen] = useState(false);
  const boxRef = useRef<HTMLSpanElement>(null);

  // 点外面 / 按 Esc 收起。没有这层，菜单打开后只有再点一次徽标才能关，
  // 而徽标可能已被选项挡住——用户就卡在一个开着却点不动的菜单前。
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (!boxRef.current?.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const switched = tenant !== serverTenant;

  // 单一模式：只展示。title 说清为什么不能切，而不是含糊地写"租户"两个字。
  if (!selectable) {
    return (
      <span
        data-testid="tenant-badge"
        title={`租户由服务端决定（DD_WEB_TENANT=${serverTenant}）。未配置 DD_WEB_TENANTS 允许清单，浏览器选择会被直接忽略，因此这里不提供切换。`}
        className="inline-flex h-8 items-center gap-1.5 rounded-full border border-rule-strong bg-panel/50 px-2.5 text-xs text-ink-muted"
      >
        <span className="text-ink-faint">租户</span>
        <span className="reading font-medium text-ink">{tenant}</span>
      </span>
    );
  }

  return (
    <span ref={boxRef} className="relative inline-flex">
      <button
        type="button"
        data-testid="tenant-badge"
        onClick={() => setOpen((v) => !v)}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={`租户：${tenant}。点击切换（可选：${allowed.join("、")}）`}
        title={
          `租户由服务端代理按 cookie 在允许清单内选择：${allowed.join("、")}；` +
          `清单外一律 403，不会静默回落到默认租户。服务端默认租户是 ${serverTenant}。`
        }
        className={clsx(
          "inline-flex h-8 items-center gap-1.5 rounded-full border px-2.5 text-xs transition-colors",
          open
            ? "border-spec-violet/70 bg-primary-soft text-primary"
            : "border-rule-strong bg-panel/50 text-ink-muted hover:border-spec-violet/60 hover:text-ink",
        )}
      >
        <span className="text-ink-faint">租户</span>
        <span className="reading font-medium text-ink">{tenant}</span>
        {switched && (
          <span className="text-ink-faint" title={`服务端默认：${serverTenant}`}>
            （已切换）
          </span>
        )}
        <Caret open={open} />
      </button>

      {open && (
        <ul
          role="listbox"
          aria-label="选择租户"
          data-testid="tenant-menu"
          className="glass absolute right-0 top-[calc(100%+6px)] z-40 min-w-[10rem] overflow-hidden rounded-[var(--radius-token)] border border-rule py-1 shadow-lg"
        >
          {allowed.map((t) => {
            const active = t === tenant;
            return (
              <li key={t} role="option" aria-selected={active}>
                <button
                  type="button"
                  data-testid="tenant-option"
                  data-tenant={t}
                  onClick={() => {
                    switchTenant(t);
                    setOpen(false);
                  }}
                  className={clsx(
                    "flex w-full items-center gap-2 px-3 py-1.5 text-left text-xs transition-colors",
                    active
                      ? "bg-primary-soft font-medium text-primary"
                      : "text-ink-muted hover:bg-paper-sunken hover:text-ink",
                  )}
                >
                  {/* 当前项打勾，并带上文字状态：只靠颜色区分对色觉障碍不友好。 */}
                  <span aria-hidden className="w-3 text-[11px]">
                    {active ? "✓" : ""}
                  </span>
                  <span className="reading">{t}</span>
                  {t === serverTenant && (
                    <span className="ml-auto text-[10px] text-ink-faint">默认</span>
                  )}
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </span>
  );
}

function Caret({ open }: { open: boolean }) {
  return (
    <svg
      width="10"
      height="10"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2.5"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden
      className={clsx("transition-transform", open && "rotate-180")}
    >
      <path d="m6 9 6 6 6-6" />
    </svg>
  );
}
