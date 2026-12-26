import { createHash, timingSafeEqual } from "node:crypto";
import { createCookieSessionStorage, redirect } from "react-router";

export interface OperatorSession {
  actor: string;
  authenticatedAt: string;
}

const SESSION_COOKIE_NAME = "__eidos_factory_console_session";
const DEFAULT_TRUSTED_PROXY_HEADER = "X-Console-Proxy-Secret";
const MAX_ACTOR_LEN = 120;

function sha256(value: string): Buffer {
  return createHash("sha256").update(value, "utf8").digest();
}

function timingSafeTextEqual(supplied: string, expected: string): boolean {
  if (!supplied || !expected) {
    return false;
  }
  return timingSafeEqual(sha256(supplied), sha256(expected));
}

function resolveSessionSecrets(env: NodeJS.ProcessEnv = process.env): string[] | null {
  const rawExplicit = env.CONSOLE_SESSION_SECRET;
  if (rawExplicit !== undefined && rawExplicit.trim().length > 0) {
    const explicit = rawExplicit.trim();
    if (explicit.length < 16) {
      return null;
    }
    return [explicit];
  }
  const apiToken = (env.FACTORY_API_TOKEN || "").trim();
  if (apiToken) {
    // Derive a domain-separated cookie signing secret without ever storing FACTORY_API_TOKEN in the cookie.
    return [createHash("sha256").update(`eidos-factory-console-session:${apiToken}`, "utf8").digest("hex")];
  }
  return null;
}

function isCookieSecure(env: NodeJS.ProcessEnv = process.env): boolean {
  const override = (env.CONSOLE_COOKIE_SECURE || "").trim().toLowerCase();
  if (override === "false" || override === "0") return false;
  if (override === "true" || override === "1") return true;
  return env.NODE_ENV === "production";
}

function sanitizeActor(raw: string | null | undefined): string {
  const cleaned = (raw || "")
    .replace(/[^\x20-\x7e]/g, "")
    .trim()
    .slice(0, MAX_ACTOR_LEN);
  return cleaned || "console-operator";
}

function buildStorage(env: NodeJS.ProcessEnv = process.env) {
  const secrets = resolveSessionSecrets(env);
  if (!secrets) {
    return null;
  }
  return createCookieSessionStorage<{ actor?: string; authenticatedAt?: string }>({
    cookie: {
      name: SESSION_COOKIE_NAME,
      httpOnly: true,
      path: "/",
      sameSite: "strict",
      secure: isCookieSecure(env),
      maxAge: 60 * 60 * 12, // 12 hours
      secrets,
    },
  });
}

/**
 * Constant-time server-side verification of an operator-supplied token against FACTORY_API_TOKEN.
 * Fails closed when FACTORY_API_TOKEN is unset or whitespace-only.
 */
export function verifyOperatorToken(supplied: string, env: NodeJS.ProcessEnv = process.env): boolean {
  const expected = (env.FACTORY_API_TOKEN || "").trim();
  const candidate = supplied.trim();
  if (!expected || !candidate) {
    return false;
  }
  return timingSafeEqual(sha256(candidate), sha256(expected));
}

export async function getOperatorSession(
  request: Request,
  env: NodeJS.ProcessEnv = process.env,
): Promise<OperatorSession | null> {
  // Optional reverse-proxy forward-auth header (e.g. OAuth2 Proxy / Authelia X-Forwarded-User).
  // When CONSOLE_TRUSTED_PROXY_SECRET is configured, require a constant-time match on
  // CONSOLE_TRUSTED_PROXY_HEADER (default X-Console-Proxy-Secret) before trusting forwarded identity.
  const trustedHeader = (env.CONSOLE_TRUSTED_USER_HEADER || "").trim();
  if (trustedHeader) {
    const proxySecret = (env.CONSOLE_TRUSTED_PROXY_SECRET || "").trim();
    let proxyAuthorized = true;
    if (proxySecret) {
      const secretHeaderName =
        (env.CONSOLE_TRUSTED_PROXY_HEADER || "").trim() || DEFAULT_TRUSTED_PROXY_HEADER;
      const suppliedProxySecret = (request.headers.get(secretHeaderName) || "").trim();
      proxyAuthorized = timingSafeTextEqual(suppliedProxySecret, proxySecret);
    }
    if (proxyAuthorized) {
      const forwarded = request.headers.get(trustedHeader);
      if (forwarded && forwarded.trim()) {
        return {
          actor: sanitizeActor(forwarded),
          authenticatedAt: new Date().toISOString(),
        };
      }
    }
  }

  const storage = buildStorage(env);
  if (!storage) {
    return null;
  }
  const session = await storage.getSession(request.headers.get("Cookie"));
  const actor = session.get("actor");
  const authenticatedAt = session.get("authenticatedAt");
  if (!actor || !authenticatedAt) {
    return null;
  }
  return { actor: sanitizeActor(actor), authenticatedAt };
}

export async function requireOperatorSession(
  request: Request,
  env: NodeJS.ProcessEnv = process.env,
): Promise<OperatorSession> {
  const existing = await getOperatorSession(request, env);
  if (existing) {
    return existing;
  }
  const url = new URL(request.url);
  const next = `${url.pathname}${url.search}`;
  const loginTarget = next && next !== "/" ? `/login?next=${encodeURIComponent(next)}` : "/login";
  throw redirect(loginTarget);
}

/**
 * Create a signed HttpOnly SameSite=Strict session Set-Cookie header containing ONLY actor identity.
 * Never embeds FACTORY_API_TOKEN in the cookie payload (INV-CONSOLE-WEB-NO-TOKEN-EXPOSURE).
 */
export async function createOperatorSessionCookie(
  actor: string,
  env: NodeJS.ProcessEnv = process.env,
): Promise<string> {
  const storage = buildStorage(env);
  if (!storage) {
    throw new Error(
      "Cannot sign operator session: set CONSOLE_SESSION_SECRET (>= 16 chars) or FACTORY_API_TOKEN.",
    );
  }
  const session = await storage.getSession();
  session.set("actor", sanitizeActor(actor));
  session.set("authenticatedAt", new Date().toISOString());
  return storage.commitSession(session);
}

export async function destroyOperatorSessionCookie(
  request: Request,
  env: NodeJS.ProcessEnv = process.env,
): Promise<string> {
  const storage = buildStorage(env);
  if (!storage) {
    const secureFlag = isCookieSecure(env) ? "; Secure" : "";
    return `${SESSION_COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Strict; Expires=Thu, 01 Jan 1970 00:00:00 GMT${secureFlag}`;
  }
  const session = await storage.getSession(request.headers.get("Cookie"));
  return storage.destroySession(session);
}
