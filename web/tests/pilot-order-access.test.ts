// @vitest-environment node
import type { NextRequest } from "next/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { GET, POST } from "@/app/api/dd/[...path]/route";

const token = "test-only-order-token-" + "a".repeat(20);
const gateway = "test-only-gateway-token-" + "b".repeat(20);
const config = {
  DD_WEB_API_BASE_URL: "http://service:8000",
  DD_WEB_API_KEY: "independent-api-key",
  DD_WEB_BASIC_AUTH: "console:password",
  DD_WEB_ALLOW_ANONYMOUS: "",
  DD_WEB_TENANT: "alpha",
  DD_WEB_TENANTS: "alpha,beta",
  DD_WEB_TRUST_PROXY_AUTH: "1",
  DD_WEB_USER_HEADER: "x-auth-request-user",
  DD_WEB_USER_TENANTS: "alice:alpha;bob:beta",
  DD_WEB_ORDER_GATEWAY_TOKEN: gateway,
  DD_WEB_ORDER_PROXY_TOKEN: token,
};
const inbound = {
  authorization: "Basic " + Buffer.from(config.DD_WEB_BASIC_AUTH).toString("base64"),
  "x-dd-order-gateway": gateway,
  "x-auth-request-user": "alice",
  "x-tenant-id": "beta",
  "x-dd-order-user": "bob",
  "x-dd-order-role": "dispatcher",
  "x-dd-order-token": "client-supplied",
};
const upstream = vi.fn(async (_url: string, _init: RequestInit) =>
  new Response("{}", { headers: { "X-DD-Order-Token": token } }),
);

async function send(path = "v1/fleet/orders/abc", headers: HeadersInit = inbound, method = "POST") {
  const req = new Request("http://console/api/dd/" + path, { method, headers }) as NextRequest;
  const handle = method === "GET" ? GET : POST;
  const res = await handle(req, { params: Promise.resolve({ path: path.split("/") }) });
  expect(res.headers.has("x-dd-order-token")).toBe(false);
  const body = await res.text();
  expect(body).not.toContain(token);
  expect(body).not.toContain(gateway);
  return res.status;
}

beforeEach(() => {
  for (const [name, value] of Object.entries(config)) vi.stubEnv(name, value);
  vi.stubGlobal("fetch", upstream);
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  upstream.mockClear();
});

describe("work-order identity at the Next route", () => {
  it.each(["v1/fleet/orders", "v1/fleet/orders/abc"])("binds the verified operator on %s", async (path) => {
    expect(await send(path)).toBe(200);
    expect(upstream).toHaveBeenCalledTimes(1);
    const init = upstream.mock.calls[0]![1];
    const sent = new Headers(init.headers);
    expect(sent.get("x-tenant-id")).toBe("alpha");
    expect(sent.get("x-api-key")).toBe(config.DD_WEB_API_KEY);
    expect(sent.get("x-dd-order-token")).toBe(token);
    expect(sent.get("x-dd-order-user")).toBe("alice");
    for (const key of ["x-dd-order-role", "x-dd-order-gateway", "x-auth-request-user", "authorization"]) {
      expect(sent.has(key)).toBe(false);
    }
    expect(init.redirect).toBe("manual");
  });

  it.each([
    ["x-dd-order-gateway", "", 403],
    ["x-dd-order-gateway", "forged", 403],
    ["x-auth-request-user", "", 403],
    ["x-auth-request-user", "alice, bob", 403],
    ["x-auth-request-user", "unlisted", 403],
    ["cookie", "dd_web_tenant=beta", 403],
    ["authorization", "", 401],
  ] satisfies [string, string, number][])("denies invalid %s before fetch", async (key, value, status) => {
    expect(await send(undefined, { ...inbound, [key]: value })).toBe(status);
    expect(upstream).not.toHaveBeenCalled();
  });

  it.each([
    ["DD_WEB_TRUST_PROXY_AUTH", "0"],
    ["DD_WEB_ORDER_GATEWAY_TOKEN", undefined],
    ["DD_WEB_ORDER_PROXY_TOKEN", undefined],
    ["DD_WEB_ORDER_PROXY_TOKEN", ""],
    ["DD_WEB_ORDER_PROXY_TOKEN", "invalid token"],
    ["DD_WEB_ORDER_PROXY_TOKEN", gateway],
    ["DD_WEB_API_KEY", token],
    ["DD_WEB_USER_HEADER", "x-dd-order-user"],
  ] satisfies [string, string | undefined][])("fails closed for bad %s config", async (key, value) => {
    vi.stubEnv(key, value);
    expect(await send()).toBe(503);
    expect(upstream).not.toHaveBeenCalled();
  });

  it.each([
    ["GET", "v1/fleet/orders"],
    ["POST", "v1/fleet/orders/abc/extra"],
    ["POST", "v1/fleet/devices"],
  ])("keeps order credentials off %s %s", async (method, path) => {
    expect(await send(path, inbound, method)).toBe(200);
    const sent = new Headers(upstream.mock.calls[0]![1].headers);
    expect(sent.has("x-dd-order-token")).toBe(false);
    expect(sent.has("x-dd-order-user")).toBe(false);
    expect(sent.has("x-dd-order-gateway")).toBe(false);
  });

  it("preserves legacy mode without forwarding browser assertions", async () => {
    vi.stubEnv("DD_WEB_ORDER_GATEWAY_TOKEN", undefined);
    vi.stubEnv("DD_WEB_ORDER_PROXY_TOKEN", undefined);
    vi.stubEnv("DD_WEB_TRUST_PROXY_AUTH", "0");
    expect(await send()).toBe(200);
    const sent = new Headers(upstream.mock.calls[0]![1].headers);
    expect(sent.has("x-dd-order-token")).toBe(false);
    expect(sent.has("x-dd-order-user")).toBe(false);
    expect(sent.has("x-dd-order-role")).toBe(false);
  });
});
