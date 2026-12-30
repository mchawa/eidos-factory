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
 * Fails closed when `CONSOLE_SESSION_SECRET`, `API_INDEX_URL`, or `PORT` is misconfigured.
 */
export function loadWebConsoleEnvConfig(
  env: NodeJS.ProcessEnv = process.env,
): WebConsoleEnvConfig {
  return {
    apiIndexUrl: resolveApiIndexUrl(undefined, env),
    sessionSecret: assertSessionSecretConfigured(env),
    cookieSecure: isCookieSecure(env),
    port: resolvePort(env),
  };
}

/**
 * Fail closed at production runtime startup when booted via `react-router-serve` without valid configuration.
 */
export function assertProductionStartupConfig(
  env: NodeJS.ProcessEnv = process.env,
  argv: readonly string[] = process.argv,
): void {
  const isServeProcess = argv.some(
    (arg) =>
      arg.includes("react-router-serve") ||
      arg.includes("@react-router/serve") ||
      arg.includes("build/server/index.js"),
  );
  if (env.NODE_ENV === "production" && !env.VITEST && isServeProcess) {
    loadWebConsoleEnvConfig(env);
  }
}
