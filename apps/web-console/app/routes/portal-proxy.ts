import { type LoaderFunctionArgs, redirect } from "react-router";

import { resolveApiIndexUrl, resolvePortalProxyOrigin } from "~/config/env.server";

const PORTAL_TICKET_RE = /^v1\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/;
const MAX_PORTAL_TICKET_LEN = 2048;
const SAFE_ORIGIN_RE = /^https?:\/\/[A-Za-z0-9.[\]:-]{1,255}$/;
const SAFE_ASSET_SEGMENT_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$/;

const FORWARDED_RESPONSE_HEADERS = [
  "content-type",
  "cache-control",
  "etag",
  "content-length",
  "pragma",
  "x-content-type-options",
  "referrer-policy",
  "x-frame-options",
  "cross-origin-resource-policy",
  "access-control-allow-origin",
] as const;

export function buildSandboxedPortalCsp(origin: string | null): string {
  if (origin && SAFE_ORIGIN_RE.test(origin)) {
    return (
      "sandbox allow-scripts; " +
      "default-src 'none'; " +
      `script-src 'unsafe-inline' ${origin}; ` +
      `style-src 'unsafe-inline' ${origin}; ` +
      `img-src data: blob: ${origin}; ` +
      `font-src data: ${origin}; ` +
      `connect-src ${origin}; ` +
      "object-src 'none'; " +
      "base-uri 'none'; " +
      "form-action 'none'; " +
      "frame-ancestors 'none'"
    );
  }
  return (
    "sandbox allow-scripts; " +
    "default-src 'none'; " +
    "script-src 'unsafe-inline'; " +
    "style-src 'unsafe-inline'; " +
    "img-src data: blob:; " +
    "font-src data:; " +
    "connect-src 'none'; " +
    "object-src 'none'; " +
    "base-uri 'none'; " +
    "form-action 'none'; " +
    "frame-ancestors 'none'"
  );
}

function validateProxyAssetTail(rawPathname: string, ticket: string, splat: string): string | null {
  const prefix = `/portal/${ticket}`;
  if (!rawPathname.startsWith(prefix)) {
    return null;
  }
  const rest = rawPathname.slice(prefix.length);
  if (!rest || rest === "/") {
    return "";
  }
  if (!rest.startsWith("/")) {
    return null;
  }
  const rawTail = rest.slice(1);
  if (
    rawTail.includes("%") ||
    rawTail.includes("\\") ||
    rawTail.includes("\0") ||
    rawTail.includes("//") ||
    /[\x00-\x1f\x7f]/.test(rawTail)
  ) {
    return null;
  }
  const effective = splat || rawTail;
  if (
    effective.includes("%") ||
    effective.includes("\\") ||
    effective.includes("\0") ||
    effective.includes("//") ||
    effective.startsWith("/") ||
    effective.endsWith("/") ||
    effective.length > 512
  ) {
    return null;
  }
  const segments = effective.split("/");
  if (segments.length > 16) {
    return null;
  }
  for (const seg of segments) {
    if (!seg || seg === "." || seg === ".." || !SAFE_ASSET_SEGMENT_RE.test(seg)) {
      return null;
    }
  }
  return effective;
}

function textError(
  message: string,
  status: number,
  extraHeaders?: Record<string, string>,
): Response {
  return new Response(message, {
    status,
    headers: {
      "Content-Type": "text/plain; charset=utf-8",
      "Cache-Control": "no-store",
      "Referrer-Policy": "no-referrer",
      "X-Content-Type-Options": "nosniff",
      ...extraHeaders,
    },
  });
}

/**
 * Reject non-GET/HEAD requests routed by React Router to `action()` with defensive 405 headers.
 */
export async function action(): Promise<Response> {
  return textError("Method not allowed.", 405, { Allow: "GET, HEAD" });
}

/**
 * Cookie-free capability-authenticated proxy for static Eidos Portal bundles.
 * NEVER reads `__eidos_web_console_session`, NEVER forwards `Cookie` or `Authorization` upstream,
 * NEVER forwards `Set-Cookie` downstream, and enforces CSP `sandbox allow-scripts` (no `allow-same-origin`).
 */
export async function loader({ request, params }: LoaderFunctionArgs): Promise<Response> {
  if (request.method !== "GET" && request.method !== "HEAD") {
    return textError("Method not allowed.", 405, { Allow: "GET, HEAD" });
  }

  const ticket = (params.ticket ?? "").trim();
  if (!ticket || ticket.length > MAX_PORTAL_TICKET_LEN || !PORTAL_TICKET_RE.test(ticket)) {
    return textError("Invalid or expired portal ticket.", 401);
  }

  let parsedUrl: URL;
  try {
    parsedUrl = new URL(request.url);
  } catch {
    return textError("Invalid portal request URL.", 400);
  }

  // Ensure trailing slash so relative `./assets/*` and `./specs/*` URLs resolve inside `/portal/:ticket/`.
  if (parsedUrl.pathname === `/portal/${ticket}`) {
    return redirect(`/portal/${ticket}/`, {
      status: 302,
      headers: {
        "Cache-Control": "private, no-store",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
      },
    });
  }

  const splat = params["*"] ?? "";
  const safeAssetPath = validateProxyAssetTail(parsedUrl.pathname, ticket, splat);
  if (safeAssetPath === null) {
    return textError("Invalid portal asset path.", 400);
  }

  let apiIndexUrl: string;
  try {
    apiIndexUrl = resolveApiIndexUrl();
  } catch {
    return textError("Portal upstream is misconfigured.", 503);
  }

  const upstreamUrl = `${apiIndexUrl}/v1/portal/${encodeURIComponent(ticket)}/${safeAssetPath}`;
  let upstream: Response;
  try {
    upstream = await fetch(upstreamUrl, {
      method: request.method,
      redirect: "manual",
      headers: {
        Accept: request.headers.get("Accept") ?? "*/*",
      },
      signal:
        typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout === "function"
          ? AbortSignal.timeout(30_000)
          : undefined,
    });
  } catch {
    return textError("Portal upstream is unavailable.", 503);
  }

  if (upstream.status >= 300 && upstream.status < 400) {
    return textError("Unexpected upstream redirect.", 502);
  }

  const hasContentEncoding = Boolean(upstream.headers.get("content-encoding"));
  const headers = new Headers();
  for (const name of FORWARDED_RESPONSE_HEADERS) {
    if (name === "content-length" && hasContentEncoding) {
      continue;
    }
    const val = upstream.headers.get(name);
    if (val) {
      headers.set(name, val);
    }
  }
  headers.set("X-Content-Type-Options", "nosniff");
  headers.set("Referrer-Policy", "no-referrer");
  headers.delete("set-cookie");

  const contentType = (headers.get("content-type") ?? "").toLowerCase();
  if (contentType.startsWith("text/html")) {
    headers.set("Content-Security-Policy", buildSandboxedPortalCsp(resolvePortalProxyOrigin(request)));
    headers.set("X-Frame-Options", "DENY");
    headers.set("Cache-Control", "private, no-store");
    headers.set("Pragma", "no-cache");
  } else if (contentType.startsWith("image/svg+xml")) {
    headers.set(
      "Content-Security-Policy",
      "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'; frame-ancestors 'none'",
    );
    headers.set("X-Frame-Options", "DENY");
  }

  if (request.method === "HEAD") {
    upstream.body?.cancel().catch(() => {});
  }

  return new Response(request.method === "HEAD" ? null : upstream.body, {
    status: upstream.status,
    headers,
  });
}
