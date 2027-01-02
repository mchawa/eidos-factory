import { MIN_SESSION_SECRET_LENGTH, parseIntStrict } from "~/lib/validation";

export { MIN_SESSION_SECRET_LENGTH };

export const DEFAULT_API_INDEX_URL = "http://127.0.0.1:8081";
export const DEFAULT_PORT = 3000;

export class SessionConfigError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "SessionConfigError";
  }
}

export interface WebConsoleEnvConfig {
  apiIndexUrl: string;
  sessionSecret: string;
  cookieSecure: boolean;
  trustProxyHeaders: boolean;
  publicOrigin: string | null;
  port: number;
}

/**
 * Resolve and validate CONSOLE_SESSION_SECRET.
 * Fails closed if unset or fewer than 32 characters after trimming.
 */
export function assertSessionSecretConfigured(env: NodeJS.ProcessEnv = process.env): string {
  const secret = (env.CONSOLE_SESSION_SECRET ?? "").trim();
  if (secret.length < MIN_SESSION_SECRET_LENGTH) {
    throw new SessionConfigError(
      `CONSOLE_SESSION_SECRET must be set to at least ${MIN_SESSION_SECRET_LENGTH} characters (fail-closed).`,
    );
  }
  return secret;
}

export function isSessionSecretConfigured(env: NodeJS.ProcessEnv = process.env): boolean {
  const secret = (env.CONSOLE_SESSION_SECRET ?? "").trim();
  return secret.length >= MIN_SESSION_SECRET_LENGTH;
}

/**
 * Resolve and validate the base URL for `apps/api-index` (`/v1/admin/*`).
 * Rejects non-HTTP(S) schemes and embedded URL credentials.
 */
export function resolveApiIndexUrl(
  override?: string | null,
  env: NodeJS.ProcessEnv = process.env,
): string {
  const raw = (override ?? env.API_INDEX_URL ?? DEFAULT_API_INDEX_URL).trim();
  if (!raw) {
    return DEFAULT_API_INDEX_URL;
  }
  let parsed: URL;
  try {
    parsed = new URL(raw);
  } catch {
    throw new SessionConfigError(`API_INDEX_URL must be a valid http:// or https:// URL (got '${raw}').`);
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new SessionConfigError(
      `API_INDEX_URL must use http:// or https:// scheme (got '${parsed.protocol}').`,
    );
  }
  if (parsed.username || parsed.password) {
    throw new SessionConfigError("API_INDEX_URL must not embed username or password credentials.");
  }
  return raw.replace(/\/+$/, "");
}

/**
 * Determine whether session cookies must include the `Secure` attribute.
 * Honors explicit `CONSOLE_COOKIE_SECURE` (`true`/`1` or `false`/`0`), defaulting to `NODE_ENV === "production"`.
 */
export function isCookieSecure(env: NodeJS.ProcessEnv = process.env): boolean {
  const override = (env.CONSOLE_COOKIE_SECURE ?? "").trim().toLowerCase();
  if (override === "false" || override === "0") return false;
  if (override === "true" || override === "1") return true;
  return env.NODE_ENV === "production";
}

/**
 * Determine whether `X-Forwarded-Host` and `X-Forwarded-Proto` proxy headers may be trusted
 * for Portal CSP origin derivation when `CONSOLE_PUBLIC_ORIGIN` is unset.
 * Defaults strictly to `false` (fail-closed) unless explicitly enabled via `CONSOLE_TRUST_PROXY_HEADERS=true|1`.
 */
export function isTrustProxyHeadersEnabled(env: NodeJS.ProcessEnv = process.env): boolean {
  const raw = (env.CONSOLE_TRUST_PROXY_HEADERS ?? "").trim().toLowerCase();
  return raw === "true" || raw === "1";
}

/**
 * Resolve and validate optional `CONSOLE_PUBLIC_ORIGIN` (bare `http://` or `https://` origin)
 * used to emit browser-matching CSP origins behind TLS-terminating reverse proxies.
 */
export function resolveConsolePublicOrigin(
  env: NodeJS.ProcessEnv = process.env,
): string | null {
  const raw = (env.CONSOLE_PUBLIC_ORIGIN ?? "").trim();
  if (!raw) {
    return null;
  }
  if (/[\s\x00-\x1f\x7f]/.test(raw)) {
    throw new SessionConfigError(
      "CONSOLE_PUBLIC_ORIGIN must not contain whitespace or control characters.",
    );
  }
  let parsed: URL;
  try {
    parsed = new URL(raw);
  } catch {
    throw new SessionConfigError(
      `CONSOLE_PUBLIC_ORIGIN must be a valid http:// or https:// origin (got '${raw}').`,
    );
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new SessionConfigError(
      `CONSOLE_PUBLIC_ORIGIN must use http:// or https:// scheme (got '${parsed.protocol}').`,
    );
  }
  if (parsed.username || parsed.password) {
    throw new SessionConfigError(
      "CONSOLE_PUBLIC_ORIGIN must not embed username or password credentials.",
    );
  }
  if (parsed.pathname !== "/" || parsed.search || parsed.hash) {
    throw new SessionConfigError(
      `CONSOLE_PUBLIC_ORIGIN must be a bare origin without path, query, or fragment (got '${raw}').`,
    );
  }
  return parsed.origin;
}

const SAFE_PORTAL_ORIGIN_RE = /^https?:\/\/[A-Za-z0-9.[\]:-]{1,255}$/;
const SAFE_PORTAL_HOST_RE = /^[A-Za-z0-9.[\]:-]{1,255}$/;

/**
 * Derive a strictly validated browser-facing origin for Portal CSP directives and CSRF checks.
 * Always prefers `CONSOLE_PUBLIC_ORIGIN` when set; only trusts `X-Forwarded-Host` / `X-Forwarded-Proto`
 * when `CONSOLE_TRUST_PROXY_HEADERS=true` (default `false`); otherwise upgrades `http:` to `https:`
 * when `CONSOLE_COOKIE_SECURE=true` using a strictly validated `Host` or request URL host.
 */
export function resolvePortalProxyOrigin(
  request: Request,
  env: NodeJS.ProcessEnv = process.env,
): string | null {
  const configuredRaw = (env.CONSOLE_PUBLIC_ORIGIN ?? "").trim();
  if (configuredRaw) {
    try {
      const configured = resolveConsolePublicOrigin(env);
      return configured && SAFE_PORTAL_ORIGIN_RE.test(configured) ? configured : null;
    } catch {
      return null;
    }
  }

  let parsed: URL;
  try {
    parsed = new URL(request.url);
  } catch {
    return null;
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    return null;
  }

  const trustProxy = isTrustProxyHeadersEnabled(env);
  const fwdProto = trustProxy
    ? (request.headers.get("x-forwarded-proto") ?? "")
        .split(",")[0]
        ?.trim()
        .toLowerCase()
    : "";
  const scheme =
    fwdProto === "https" || isCookieSecure(env) ? "https:" : parsed.protocol;

  const rawFwdHost = trustProxy ? request.headers.get("x-forwarded-host") : null;
  const fwdHost = rawFwdHost ? (rawFwdHost.split(",")[0]?.trim() ?? "") : "";
  const hostHeader = (request.headers.get("host") ?? "").trim();

  let chosenHost: string;
  if (trustProxy && rawFwdHost !== null && rawFwdHost.trim() !== "") {
    chosenHost = fwdHost;
  } else if (hostHeader) {
    chosenHost = hostHeader;
  } else {
    chosenHost = parsed.host;
  }

  if (!chosenHost || !SAFE_PORTAL_HOST_RE.test(chosenHost)) {
    return null;
  }

  try {
    const candidate = new URL(`${scheme}//${chosenHost}`);
    if (
      (candidate.protocol !== "http:" && candidate.protocol !== "https:") ||
      candidate.username ||
      candidate.password ||
      candidate.pathname !== "/" ||
      candidate.search ||
      candidate.hash
    ) {
      return null;
    }
    return SAFE_PORTAL_ORIGIN_RE.test(candidate.origin) ? candidate.origin : null;
  } catch {
    return null;
  }
}

/**
 * Resolve and validate the HTTP listen port (1..65535, default 3000).
 */
export function resolvePort(env: NodeJS.ProcessEnv = process.env): number {
  const parsed = parseIntStrict(env.PORT, { min: 1, max: 65_535, defaultValue: DEFAULT_PORT });
  if (parsed === null) {
    throw new SessionConfigError(`PORT must be an integer between 1 and 65535 (got '${env.PORT ?? ""}').`);
  }
  return parsed;
}

/**
 * Load and validate the complete typed server environment configuration for `apps/web-console`.
 * Fails closed when `CONSOLE_SESSION_SECRET`, `API_INDEX_URL`, `CONSOLE_PUBLIC_ORIGIN`, or `PORT` is misconfigured.
 */
export function loadWebConsoleEnvConfig(
  env: NodeJS.ProcessEnv = process.env,
): WebConsoleEnvConfig {
  return {
    apiIndexUrl: resolveApiIndexUrl(undefined, env),
    sessionSecret: assertSessionSecretConfigured(env),
    cookieSecure: isCookieSecure(env),
    trustProxyHeaders: isTrustProxyHeadersEnabled(env),
    publicOrigin: resolveConsolePublicOrigin(env),
    port: resolvePort(env),
  };
}

/**
 * Fail closed at production runtime startup when booted via `server.mjs` or `react-router-serve` without valid configuration.
 */
export function assertProductionStartupConfig(
  env: NodeJS.ProcessEnv = process.env,
  argv: readonly string[] = process.argv,
): void {
  const isServeProcess = argv.some(
    (arg) =>
      arg.includes("server.mjs") ||
      arg.includes("react-router-serve") ||
      arg.includes("@react-router/serve") ||
      arg.includes("build/server/index.js"),
  );
  if (env.NODE_ENV === "production" && !env.VITEST && isServeProcess) {
    loadWebConsoleEnvConfig(env);
  }
}
