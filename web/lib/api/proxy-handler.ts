/**
 * `/api/dd/*` — the console's server-side proxy to the data_dog service.
 *
 * The upstream API key stays server-side. The optional site login uses a
 * same-origin HttpOnly session cookie, scoped to the console API proxy.
 * See `lib/api/proxy.ts` for why (Next.js inlines `NEXT_PUBLIC_*` into the
 * client bundle) and for the config/auth rules.
 *
 * The body lives here (plain `Request` → `Response`, no Next runtime types) so
 * it is testable without booting Next; `app/api/dd/[...path]/route.ts` is a thin
 * adapter.
 */
import {
  buildUpstreamHeaders,
  buildUpstreamUrl,
  checkConsoleAuth,
  resolveIdentity,
  resolveProxyConfig,
  sanitizeApiPath,
  type ProxyConfig,
} from "./proxy";

/** Response headers worth passing back to the browser. */
const FORWARD_RESPONSE_HEADERS = ["content-type", "x-request-id", "traceparent"];
const SESSION_COOKIE = "dd_site_session";
const SAFE_SESSION = /^[A-Za-z0-9._~-]{24,512}$/;

function sessionToken(headers: Headers): string {
  const matches = (headers.get("cookie") ?? "").split(";").map(v => v.trim())
    .filter(v => v.startsWith(SESSION_COOKIE + "="));
  const token = matches.length === 1 ? matches[0]!.slice(SESSION_COOKIE.length + 1) : "";
  return SAFE_SESSION.test(token) ? token : "";
}

function sameSiteWrite(req: Request): boolean {
  const url = new URL(req.url);
  const host = req.headers.get("host") ?? url.host;
  const protocol = req.headers.get("x-forwarded-proto") === "https" ? "https:" : url.protocol;
  const origin = req.headers.get("origin");
  if (!origin || origin !== protocol + "//" + host) return false;
  const site = req.headers.get("sec-fetch-site");
  return !site || site === "same-origin";
}

function errorJson(
  status: number,
  error: string,
  detail: string,
  extra?: Record<string, string>,
): Response {
  return new Response(JSON.stringify({ ok: false, error, detail }), {
    status,
    headers: { "Content-Type": "application/json", "Cache-Control": "no-store", ...extra },
  });
}

export async function proxyRequest(
  req: Request,
  path: string[],
  env: Record<string, string | undefined> = process.env,
): Promise<Response> {
  const cfg: ProxyConfig = resolveProxyConfig(env);

  const auth = checkConsoleAuth(req.headers.get("authorization"), cfg);
  if (!auth.ok) {
    return errorJson(auth.status, "denied", auth.message, auth.headers);
  }

  // Identity/tenant: server config by default; opt-in allow-list for tenant
  // selection, opt-in trusted-proxy identity for per-user authorization.
  // Anything outside the configured sets is a 403 (fail closed), never a
  // silent fallback.
  const who = resolveIdentity(req.headers, cfg);
  if (!who.ok) {
    return errorJson(who.status, "denied", who.message);
  }

  const apiPath = sanitizeApiPath(path);
  if (!apiPath) {
    // 404 rather than 403: an unknown path genuinely has no route, and the
    // console should not describe the service's surface.
    return errorJson(404, "not_found", "该路径不在此控制台可访问的 API 范围内");
  }

  const target = buildUpstreamUrl(cfg, apiPath, new URL(req.url).search);
  const method = req.method.toUpperCase();
  const isFleetStream =
    method === "GET" && /^v1\/fleet\/devices\/[^/]+\/stream$/.test(apiPath);
  const hasBody = method !== "GET" && method !== "HEAD";
  const login = apiPath === "v1/admin/login" && method === "POST";
  const logout = apiPath === "v1/admin/logout" && method === "POST";
  const session = sessionToken(req.headers);
  if (hasBody && (session || apiPath.startsWith("v1/admin/")) && !sameSiteWrite(req)) {
    return errorJson(403, "denied", "请从控制台本身提交操作。");
  }
  const upstreamHeaders = buildUpstreamHeaders(req.headers, cfg, who.tenant);
  upstreamHeaders.delete("X-DD-Admin-Session");
  if (session && !login) upstreamHeaders.set("X-DD-Admin-Session", session);

  let upstream: Response;
  try {
    upstream = await fetch(target, {
      method,
      headers: upstreamHeaders,
      body: hasBody ? await req.arrayBuffer() : undefined,
      // Do not follow redirects implicitly: the browser sees the 3xx and the
      // service's own contract stays visible (same stance as the Python side).
      redirect: "manual",
      cache: "no-store",
      ...(isFleetStream ? { signal: req.signal } : {}),
    });
  } catch (err) {
    const detail = err instanceof Error ? `${err.name}: ${err.message}` : String(err);
    return errorJson(503, "unavailable", `后端不可达：${detail}`);
  }

  const headers = new Headers();
  for (const name of FORWARD_RESPONSE_HEADERS) {
    const value = upstream.headers.get(name);
    if (value) headers.set(name, value);
  }
  headers.set("Cache-Control", "no-store");
  // Only the trusted sign-in endpoint can issue a session, never browser headers.
  // The upstream token is deliberately absent from the response allow-list.
  if ((login && upstream.ok) || logout || (session && upstream.status === 401)) {
    const token = login && upstream.ok ? upstream.headers.get("x-dd-session-token") : "";
    if (login && upstream.ok && (!token || !SAFE_SESSION.test(token))) {
      return errorJson(502, "unavailable", "登录响应不完整，请检查服务端版本。");
    }
    const secure = new URL(req.url).protocol === "https:" ||
      req.headers.get("x-forwarded-proto") === "https";
    headers.set("set-cookie", SESSION_COOKIE + "=" + (token || "") +
      "; Path=/api/dd; HttpOnly; SameSite=Strict" + (secure ? "; Secure" : "") +
      (token ? "" : "; Max-Age=0"));
  }
  if (isFleetStream && upstream.ok && headers.get("content-type")?.startsWith("text/event-stream")) {
    headers.set("X-Accel-Buffering", "no");
    headers.set("Cache-Control", "no-store, no-transform");
    return new Response(upstream.body, { status: upstream.status, headers });
  }
  const payload = await upstream.arrayBuffer();
  return new Response(payload, { status: upstream.status, headers });
}
