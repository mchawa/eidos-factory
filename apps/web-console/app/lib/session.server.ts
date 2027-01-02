import { createCipheriv, createDecipheriv, hkdfSync, randomBytes } from "node:crypto";
import { redirect } from "react-router";

import {
  assertProductionStartupConfig,
  assertSessionSecretConfigured,
  isCookieSecure,
  isSessionSecretConfigured,
  MIN_SESSION_SECRET_LENGTH,
  SessionConfigError,
} from "~/config/env.server";
import { safeNextPath } from "./validation";

export {
  assertProductionStartupConfig,
  assertSessionSecretConfigured,
  isCookieSecure,
  isSessionSecretConfigured,
  MIN_SESSION_SECRET_LENGTH,
  SessionConfigError,
};
export const SESSION_COOKIE_NAME = "__eidos_web_console_session";
export const DEFAULT_SESSION_TTL_SECONDS = 60 * 60 * 12; // 12 hours

const COOKIE_VERSION = "v1";
const HKDF_INFO = Buffer.from("eidos-web-console-session-v1", "utf8");
const COOKIE_AAD = Buffer.from(`${COOKIE_VERSION}:${SESSION_COOKIE_NAME}`, "utf8");
const SALT_BYTES = 16;
const IV_BYTES = 12;
const AUTH_TAG_BYTES = 16;
const KEY_BYTES = 32;
const MAX_ACTOR_LEN = 120;
const EPOCH_EXPIRES = "Thu, 01 Jan 1970 00:00:00 GMT";

export interface AdminSession {
  actor: string;
  token: string;
  iat: number;
  exp: number;
}

export interface PublicSessionInfo {
  actor: string;
  expiresAt: string;
}

interface EncryptedSessionPayload {
  v: 1;
  actor: string;
  token: string;
  iat: number;
  exp: number;
}

export function sanitizeActor(raw: string | null | undefined): string {
  const cleaned = (raw ?? "")
    .replace(/[^\x20-\x7e]/g, "")
    .trim()
    .slice(0, MAX_ACTOR_LEN);
  return cleaned || "console-operator";
}

function deriveAesKey(secret: string, salt: Buffer): Buffer {
  const derived = hkdfSync("sha256", Buffer.from(secret, "utf8"), salt, HKDF_INFO, KEY_BYTES);
  return Buffer.from(derived);
}

function parseCookieHeader(cookieHeader: string | null): Map<string, string> {
  const result = new Map<string, string>();
  if (!cookieHeader) return result;
  for (const part of cookieHeader.split(";")) {
    const idx = part.indexOf("=");
    if (idx <= 0) continue;
    const name = part.slice(0, idx).trim();
    const val = part.slice(idx + 1).trim();
    if (name) {
      result.set(name, val);
    }
  }
  return result;
}

function decodeBase64UrlStrict(encoded: string): Buffer | null {
  if (!encoded || !/^[A-Za-z0-9_-]+$/.test(encoded)) {
    return null;
  }
  try {
    return Buffer.from(encoded, "base64url");
  } catch {
    return null;
  }
}

/**
 * Create a stateless AEAD-encrypted (HKDF-SHA256 + AES-256-GCM) HttpOnly SameSite=Strict session cookie.
 * Uses a fresh 16-byte HKDF salt, fresh 12-byte GCM IV, authenticated `exp` timestamp, and AAD.
 * The admin bearer token is encrypted inside ciphertext and never appears in plaintext or client JS.
 */
export function createSessionCookie(
  input: {
    token: string;
    actor?: string;
    ttlSeconds?: number;
    nowMs?: number;
  },
  env: NodeJS.ProcessEnv = process.env,
): string {
  const secret = assertSessionSecretConfigured(env);
  const token = input.token.trim();
  if (!token) {
    throw new Error("Admin token is required to establish a session.");
  }
  const ttlSeconds = Math.max(60, Math.min(86_400, Math.floor(input.ttlSeconds ?? DEFAULT_SESSION_TTL_SECONDS)));
  const nowSec = Math.floor((input.nowMs ?? Date.now()) / 1000);
  const payload: EncryptedSessionPayload = {
    v: 1,
    actor: sanitizeActor(input.actor),
    token,
    iat: nowSec,
    exp: nowSec + ttlSeconds,
  };

  const salt = randomBytes(SALT_BYTES);
  const iv = randomBytes(IV_BYTES);
  const key = deriveAesKey(secret, salt);

  const cipher = createCipheriv("aes-256-gcm", key, iv);
  cipher.setAAD(COOKIE_AAD);
  const ciphertext = Buffer.concat([
    cipher.update(JSON.stringify(payload), "utf8"),
    cipher.final(),
  ]);
  const authTag = cipher.getAuthTag();

  const cookieValue = [
    COOKIE_VERSION,
    salt.toString("base64url"),
    iv.toString("base64url"),
    ciphertext.toString("base64url"),
    authTag.toString("base64url"),
  ].join(".");

  const parts = [
    `${SESSION_COOKIE_NAME}=${cookieValue}`,
    "Path=/",
    "HttpOnly",
    "SameSite=Strict",
    `Max-Age=${ttlSeconds}`,
  ];
  if (isCookieSecure(env)) {
    parts.push("Secure");
  }
  return parts.join("; ");
}

/**
 * Decrypt and verify the stateless AEAD session cookie.
 * Returns null if secret is misconfigured, cookie is missing/tampered/malformed, or `exp` has elapsed.
 */
export function readAdminSession(
  request: Request,
  env: NodeJS.ProcessEnv = process.env,
  nowMs: number = Date.now(),
): AdminSession | null {
  if (!isSessionSecretConfigured(env)) {
    return null;
  }
  const secret = assertSessionSecretConfigured(env);
  const cookies = parseCookieHeader(request.headers.get("Cookie"));
  const raw = cookies.get(SESSION_COOKIE_NAME);
  if (!raw) {
    return null;
  }

  const segments = raw.split(".");
  if (segments.length !== 5 || segments[0] !== COOKIE_VERSION) {
    return null;
  }

  const salt = decodeBase64UrlStrict(segments[1] ?? "");
  const iv = decodeBase64UrlStrict(segments[2] ?? "");
  const ciphertext = decodeBase64UrlStrict(segments[3] ?? "");
  const authTag = decodeBase64UrlStrict(segments[4] ?? "");

  if (
    !salt ||
    salt.length !== SALT_BYTES ||
    !iv ||
    iv.length !== IV_BYTES ||
    !ciphertext ||
    ciphertext.length === 0 ||
    !authTag ||
    authTag.length !== AUTH_TAG_BYTES
  ) {
    return null;
  }

  try {
    const key = deriveAesKey(secret, salt);
    const decipher = createDecipheriv("aes-256-gcm", key, iv);
    decipher.setAAD(COOKIE_AAD);
    decipher.setAuthTag(authTag);
    const plaintext = Buffer.concat([decipher.update(ciphertext), decipher.final()]).toString("utf8");
    const parsed = JSON.parse(plaintext) as Partial<EncryptedSessionPayload>;

    if (
      parsed.v !== 1 ||
      typeof parsed.token !== "string" ||
      !parsed.token.trim() ||
      typeof parsed.actor !== "string" ||
      typeof parsed.iat !== "number" ||
      typeof parsed.exp !== "number" ||
      !Number.isFinite(parsed.iat) ||
      !Number.isFinite(parsed.exp)
    ) {
      return null;
    }

    const nowSec = Math.floor(nowMs / 1000);
    if (nowSec >= parsed.exp || parsed.iat > nowSec + 60) {
      return null;
    }

    return {
      actor: sanitizeActor(parsed.actor),
      token: parsed.token.trim(),
      iat: parsed.iat,
      exp: parsed.exp,
    };
  } catch {
    return null;
  }
}

/**
 * Clear the operator session cookie explicitly with `Expires=Thu, 01 Jan 1970 00:00:00 GMT`
 * (React Router v8 / RFC 6265 epoch expiry).
 */
export function clearSessionCookie(env: NodeJS.ProcessEnv = process.env): string {
  const parts = [
    `${SESSION_COOKIE_NAME}=`,
    "Path=/",
    "HttpOnly",
    "SameSite=Strict",
    `Expires=${EPOCH_EXPIRES}`,
  ];
  if (isCookieSecure(env)) {
    parts.push("Secure");
  }
  return parts.join("; ");
}

/**
 * Build a 302 redirect to `/login` (preserving a sanitized `next` path) while clearing the session cookie.
 */
export function redirectToLoginClearingSession(
  request: Request,
  env: NodeJS.ProcessEnv = process.env,
  nextPathOverride?: string,
): Response {
  let loginTarget = "/login";
  try {
    const rawNext =
      nextPathOverride !== undefined
        ? nextPathOverride
        : (() => {
            const url = new URL(request.url);
            return `${url.pathname}${url.search}`;
          })();
    const next = safeNextPath(rawNext);
    if (next !== "/") {
      loginTarget = `/login?next=${encodeURIComponent(next)}`;
    }
  } catch {
    loginTarget = "/login";
  }
  return redirect(loginTarget, {
    headers: {
      "Set-Cookie": clearSessionCookie(env),
    },
  });
}

/**
 * Enforce an authenticated admin session on protected server loaders and actions.
 * - Fails closed with HTTP 503 if CONSOLE_SESSION_SECRET is missing or < 32 chars.
 * - Redirects to /login (and clears any invalid/expired cookie) if unauthenticated.
 */
export function requireAdminSession(
  request: Request,
  env: NodeJS.ProcessEnv = process.env,
  nowMs: number = Date.now(),
  nextPathOverride?: string,
): AdminSession {
  if (!isSessionSecretConfigured(env)) {
    throw new Response(
      `Web Console misconfigured: CONSOLE_SESSION_SECRET must be set to at least ${MIN_SESSION_SECRET_LENGTH} characters.`,
      { status: 503 },
    );
  }
  const session = readAdminSession(request, env, nowMs);
  if (session) {
    return session;
  }
  throw redirectToLoginClearingSession(request, env, nextPathOverride);
}

/**
 * Strip the bearer token before returning session metadata to React components.
 */
export function toPublicSessionInfo(session: AdminSession): PublicSessionInfo {
  return {
    actor: session.actor,
    expiresAt: new Date(session.exp * 1000).toISOString(),
  };
}

assertProductionStartupConfig();
