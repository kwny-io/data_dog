"use client";

import { useState, type FormEvent } from "react";
import { request } from "@/lib/api/client";
import { accountField, accountMessage, loginDestination, type AdminRole } from "@/lib/admin-users";
import { ConsoleIcon } from "./ConsoleIcon";
import { PageHeading } from "./Workspace";
import { Button, ErrorState } from "./ui/primitives";

export function AdminLogin() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const form = event.currentTarget;
    const values = new FormData(form);
    setBusy(true);
    setError("");
    try {
      await request<{ username: string; role: AdminRole }>("/v1/admin/login", {
        method: "POST",
        body: {
          username: String(values.get("username")).trim(),
          password: values.get("password"),
        },
      });
      form.reset();
      const destination = new URLSearchParams(window.location.search).get("next");
      window.location.replace(loginDestination(destination));
    } catch (err) {
      const password = form.elements.namedItem("password") as HTMLInputElement;
      password.value = "";
      setBusy(false);
      setError(accountMessage(err, true));
      password.focus();
    }
  }

  return (
    <div className="dd-login-box dd-card">
      <div className="dd-login-art" aria-hidden="true">
        <span>Data Dog</span>
        <p>遥测故障调查台</p>
      </div>
      <section className="dd-section space-y-6">
        <PageHeading title="登录控制台" hint="使用本站分配的个人账号登录。">
          {null}
        </PageHeading>
        <form method="post" onSubmit={submit} className="space-y-5" aria-busy={busy}>
          <label className="block">
            登录名
            <input name="username" className={accountField} autoComplete="username"
              autoCapitalize="none" spellCheck={false} maxLength={48} required />
          </label>
          <label className="block">
            密码
            <input name="password" className={accountField} type="password"
              autoComplete="current-password" maxLength={128} required />
          </label>
          {error && <ErrorState title={error} />}
          <Button className="w-full" type="submit" variant="primary" disabled={busy}>
            {busy ? "正在登录" : "登录"}
            <ConsoleIcon name="arrow" size={16} />
          </Button>
        </form>
        <p className="text-ink-muted text-xs">忘记密码或账号已停用，请联系本站系统管理员。</p>
      </section>
    </div>
  );
}
