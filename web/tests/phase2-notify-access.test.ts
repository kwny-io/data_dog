// @vitest-environment node
import type { NextRequest } from "next/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { GET, POST, PUT } from "@/app/api/dd/[...path]/route";

const handlers = { GET, POST, PUT };
type Method = keyof typeof handlers;
const token = "t".repeat(40);
const gateway = "g".repeat(40);
const config = {
  DD_WEB_API_BASE_URL: "http://service.invalid",
  DD_WEB_API_KEY: "api-only",
  DD_WEB_BASIC_AUTH: "console:test",
  DD_WEB_ALLOW_ANONYMOUS: "",
  DD_WEB_TENANTS: "alpha,beta",
  DD_WEB_TENANT: "alpha",
  DD_WEB_TRUST_PROXY_AUTH: "1",
  DD_WEB_USER_HEADER: "x-auth-request-user",
  DD_WEB_USER_TENANTS: "alice:alpha;bob:beta",
  DD_WEB_ORDER_GATEWAY_TOKEN: gateway,
  DD_WEB_ORDER_PROXY_TOKEN: token,
};
const verified = {
  authorization: "Basic " + Buffer.from(config.DD_WEB_BASIC_AUTH).toString("base64"),
  "x-auth-request-user": "alice",
  "x-dd-order-gateway": gateway,
  "x-dd-order-user": "spoof",
  "x-dd-order-token": "spoof",
  "x-dd-order-role": "dispatcher",
  "x-tenant-id": "beta",
};
const fetchMock = vi.fn(async (_url: string, _init: RequestInit) => new Response("{}", {
  headers: { "X-DD-Order-Token": token, "X-DD-Order-User": "internal" },
}));

async function request(method: Method, path: string, changes: Record<string, string> = {}) {
  const req = new Request("http://console.invalid/api/dd/" + path, {
    method, headers: { ...verified, ...changes },
  }) as NextRequest;
  const response = await handlers[method](req, { params: Promise.resolve({ path: path.split("/") }) });
  expect(response.headers.has("x-dd-order-token")).toBe(false);
  expect(response.headers.has("x-dd-order-user")).toBe(false);
  const body = await response.text();
  expect(body).not.toContain(token);
  expect(body).not.toContain(gateway);
  return response.status;
}

beforeEach(() => {
  for (const [key, value] of Object.entries(config)) vi.stubEnv(key, value);
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  fetchMock.mockClear();
});

const writes: [Method, string][] = [
  ["PUT", "v1/oncall"],
  ["POST", "v1/alerts/event-123/ack"],
];

describe("notification identity at the same-origin adapter", () => {
  it.each(writes)("binds verified user and tenant on %s %s", async (method, path) => {
    expect(await request(method, path)).toBe(200);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe(config.DD_WEB_API_BASE_URL + "/" + path);
    expect(init.method).toBe(method);
    expect(init.redirect).toBe("manual");
    const sent = new Headers(init.headers);
    expect(sent.get("x-tenant-id")).toBe("alpha");
    expect(sent.get("x-dd-order-user")).toBe("alice");
    expect(sent.get("x-dd-order-token")).toBe(token);
    for (const name of ["x-dd-order-gateway", "authorization", "x-auth-request-user", "x-dd-order-role"]) {
      expect(sent.has(name)).toBe(false);
    }
  });

  it.each(writes)("rejects untrusted %s %s before forwarding", async (method, path) => {
    expect(await request(method, path, { "x-dd-order-gateway": "wrong" })).toBe(403);
    expect(await request(method, path, { "x-auth-request-user": "unknown" })).toBe(403);
    expect(await request(method, path, { cookie: "dd_web_tenant=beta" })).toBe(403);
    expect(await request(method, path, { authorization: "" })).toBe(401);
    vi.stubEnv("DD_WEB_ORDER_PROXY_TOKEN", undefined);
    expect(await request(method, path)).toBe(503);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it.each([
    ["GET", "v1/oncall"],
    ["GET", "v1/notifications"],
    ["POST", "v1/oncall"],
    ["PUT", "v1/oncall/other"],
    ["PUT", "v1/alerts/event-123/ack"],
    ["POST", "v1/alerts/event-123/ack/extra"],
    ["POST", "v1/alerts/event-123/feedback"],
    ["POST", "v1/notifications"],
  ] satisfies [Method, string][])("keeps credentials off %s %s", async (method, path) => {
    expect(await request(method, path, { "x-dd-order-gateway": "" })).toBe(200);
    const sent = new Headers(fetchMock.mock.calls[0]![1].headers);
    expect(sent.has("x-dd-order-user")).toBe(false);
    expect(sent.has("x-dd-order-token")).toBe(false);
    expect(sent.has("x-dd-order-gateway")).toBe(false);
  });

  it.each(writes)("keeps legacy %s %s free of client credentials", async (method, path) => {
    vi.stubEnv("DD_WEB_ORDER_GATEWAY_TOKEN", undefined);
    vi.stubEnv("DD_WEB_ORDER_PROXY_TOKEN", undefined);
    vi.stubEnv("DD_WEB_TRUST_PROXY_AUTH", "0");
    expect(await request(method, path)).toBe(200);
    const sent = new Headers(fetchMock.mock.calls[0]![1].headers);
    expect(sent.has("x-dd-order-token")).toBe(false);
    expect(sent.has("x-dd-order-user")).toBe(false);
  });
});
