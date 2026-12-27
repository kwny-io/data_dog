// @vitest-environment node
import { afterEach, describe, expect, it, vi } from "vitest";
import { proxyRequest } from "@/lib/api/proxy-handler";
import { api, request as apiRequest } from "@/lib/api/client";

const origin = "https://console.test";
const token = "t".repeat(43);
const cookie = "dd_site_session=" + token;

function request(path: string, method: string, headers: Record<string, string> = {}) {
  const req = new Request(origin + "/api/dd/" + path, {
    method, headers: { origin, ...headers },
  });
  return proxyRequest(req, path.split("/"), { DD_WEB_TENANT: "site" });
}

function backend(status = 200, issued?: string) {
  const fetcher = vi.fn(async (_url: string, _init: RequestInit) =>
    new Response("{}", { status, headers: issued ? { "X-DD-Session-Token": issued } : {} }));
  vi.stubGlobal("fetch", fetcher);
  return fetcher;
}

afterEach(() => vi.unstubAllGlobals());

it("shows a not-ready probe with its checks and still rejects other 503 responses", async () => {
  const probe = { status: "not_ready", checks: { investigation_workers: { ok: false } } };
  vi.stubGlobal("fetch", async () => Response.json(probe, { status: 503 }));
  expect(await api.ready()).toEqual(probe);
  await expect(apiRequest("/v1/admin/users")).rejects.toMatchObject({ status: 503 });
  backend(503);
  await expect(api.ready()).rejects.toMatchObject({ status: 503 });
});

describe("site session gateway", () => {
  it("turns only an upstream login token into a scoped browser session", async () => {
    const fetcher = backend(200, token);
    const res = await request("v1/admin/login", "POST", { cookie });
    expect(res.headers.get("set-cookie")).toBe(cookie + "; Path=/api/dd; HttpOnly; SameSite=Strict; Secure");
    expect(res.headers.has("x-dd-session-token")).toBe(false);
    expect(new Headers(fetcher.mock.calls[0]![1].headers).has("x-dd-admin-session")).toBe(false);
    expect(await res.text()).not.toContain(token);
  });

  it("forwards only the cookie session, keeping other cookies and client identity out", async () => {
    const fetcher = backend(200, token);
    const res = await request("v1/fleet/devices", "GET", {
      cookie: "unused=example; " + cookie, "X-DD-Admin-Session": "client", "X-Tenant-Id": "other",
    });
    const sent = new Headers(fetcher.mock.calls[0]![1].headers);
    expect(sent.get("x-dd-admin-session")).toBe(token);
    expect(sent.get("x-tenant-id")).toBe("site");
    expect(sent.has("cookie")).toBe(false);
    expect(res.headers.has("set-cookie")).toBe(false);
    expect(res.headers.has("x-dd-session-token")).toBe(false);
  });

  it("requires same-origin writes for login and authenticated business changes", async () => {
    const fetcher = backend();
    expect((await request("v1/admin/login", "POST", { origin: "https://other.test" })).status).toBe(403);
    expect((await request("v1/fleet/orders", "POST", { cookie, "sec-fetch-site": "cross-site" })).status).toBe(403);
    expect(fetcher).not.toHaveBeenCalled();
  });

  it("rejects a successful login missing its session and never sets a token for failed login", async () => {
    backend();
    expect((await request("v1/admin/login", "POST")).status).toBe(502);
    backend(401, token);
    expect((await request("v1/admin/login", "POST")).headers.has("set-cookie")).toBe(false);
  });

  it("clears the session at logout and on expired authentication", async () => {
    backend();
    expect((await request("v1/admin/logout", "POST", { cookie })).headers.get("set-cookie")).toContain("Max-Age=0");
    backend(401);
    expect((await request("v1/admin/users", "GET", { cookie })).headers.get("set-cookie")).toContain("Max-Age=0");
  });
});
