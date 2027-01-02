import { describe, expect, it } from "vitest";

import {
  assertProductionStartupConfig,
  assertSessionSecretConfigured,
  DEFAULT_API_INDEX_URL,
  DEFAULT_PORT,
  isCookieSecure,
  isSessionSecretConfigured,
  isTrustProxyHeadersEnabled,
  loadWebConsoleEnvConfig,
  resolveApiIndexUrl,
  resolveConsolePublicOrigin,
  resolvePort,
  resolvePortalProxyOrigin,
  SessionConfigError,
} from "../app/config/env.server";

const VALID_SECRET = "web-console-env-config-test-secret-01234567";

describe("Web Console server environment configuration (app/config/env.server.ts)", () => {
  it("loads typed configuration defaults and strips trailing slashes from API_INDEX_URL", () => {
    const cfg = loadWebConsoleEnvConfig({
      NODE_ENV: "production",
      API_INDEX_URL: "https://api-index.internal:8081///",
      CONSOLE_SESSION_SECRET: VALID_SECRET,
      CONSOLE_PUBLIC_ORIGIN: "https://console.acme.example/",
      PORT: "4000",
    });

    expect(cfg).toEqual({
      apiIndexUrl: "https://api-index.internal:8081",
      sessionSecret: VALID_SECRET,
      cookieSecure: true,
      trustProxyHeaders: false,
      publicOrigin: "https://console.acme.example",
      port: 4000,
    });

    const defaults = loadWebConsoleEnvConfig({
      NODE_ENV: "development",
      CONSOLE_SESSION_SECRET: VALID_SECRET,
    });
    expect(defaults.apiIndexUrl).toBe(DEFAULT_API_INDEX_URL);
    expect(defaults.cookieSecure).toBe(false);
    expect(defaults.trustProxyHeaders).toBe(false);
    expect(defaults.publicOrigin).toBeNull();
    expect(defaults.port).toBe(DEFAULT_PORT);

    expect(isTrustProxyHeadersEnabled({})).toBe(false);
    expect(isTrustProxyHeadersEnabled({ CONSOLE_TRUST_PROXY_HEADERS: "false" })).toBe(false);
    expect(isTrustProxyHeadersEnabled({ CONSOLE_TRUST_PROXY_HEADERS: "true" })).toBe(true);
    expect(isTrustProxyHeadersEnabled({ CONSOLE_TRUST_PROXY_HEADERS: "1" })).toBe(true);
  });

  it("enforces fail-closed validation for CONSOLE_SESSION_SECRET, API_INDEX_URL, CONSOLE_PUBLIC_ORIGIN, and PORT", () => {
    expect(isSessionSecretConfigured({})).toBe(false);
    expect(isSessionSecretConfigured({ CONSOLE_SESSION_SECRET: "short" })).toBe(false);
    expect(() => assertSessionSecretConfigured({})).toThrow(SessionConfigError);

    expect(() => resolveApiIndexUrl("ftp://api-index:8081")).toThrow(SessionConfigError);
    expect(() => resolveApiIndexUrl("not-a-url")).toThrow(SessionConfigError);
    expect(() => resolveApiIndexUrl("https://user:pass@api-index:8081")).toThrow(
      SessionConfigError,
    );
    expect(resolveApiIndexUrl("")).toBe(DEFAULT_API_INDEX_URL);

    expect(resolveConsolePublicOrigin({})).toBeNull();
    expect(resolveConsolePublicOrigin({ CONSOLE_PUBLIC_ORIGIN: "   " })).toBeNull();
    expect(
      resolveConsolePublicOrigin({ CONSOLE_PUBLIC_ORIGIN: "https://console.acme.example:8443" }),
    ).toBe("https://console.acme.example:8443");
    expect(() =>
      resolveConsolePublicOrigin({ CONSOLE_PUBLIC_ORIGIN: "javascript:alert(1)" }),
    ).toThrow(SessionConfigError);
    expect(() =>
      resolveConsolePublicOrigin({ CONSOLE_PUBLIC_ORIGIN: "https://user:pass@console.acme.example" }),
    ).toThrow(SessionConfigError);
    expect(() =>
      resolveConsolePublicOrigin({ CONSOLE_PUBLIC_ORIGIN: "https://console.acme.example/prefix" }),
    ).toThrow(SessionConfigError);
    expect(() =>
      resolveConsolePublicOrigin({ CONSOLE_PUBLIC_ORIGIN: "https://console.acme.example; script-src *" }),
    ).toThrow(SessionConfigError);

    expect(() => resolvePort({ PORT: "0" })).toThrow(SessionConfigError);
    expect(() => resolvePort({ PORT: "70000" })).toThrow(SessionConfigError);
    expect(() => resolvePort({ PORT: "abc" })).toThrow(SessionConfigError);
    expect(resolvePort({ PORT: "" })).toBe(DEFAULT_PORT);

    expect(isCookieSecure({ NODE_ENV: "production", CONSOLE_COOKIE_SECURE: "false" })).toBe(false);
    expect(isCookieSecure({ NODE_ENV: "development", CONSOLE_COOKIE_SECURE: "true" })).toBe(true);
    expect(isCookieSecure({ NODE_ENV: "development", CONSOLE_COOKIE_SECURE: "1" })).toBe(true);
    expect(isCookieSecure({ NODE_ENV: "production", CONSOLE_COOKIE_SECURE: "0" })).toBe(false);

    expect(() =>
      assertProductionStartupConfig(
        { NODE_ENV: "production", CONSOLE_SESSION_SECRET: VALID_SECRET, API_INDEX_URL: "ftp://bad" },
        ["node", "./server.mjs", "./build/server/index.js"],
      ),
    ).toThrow(SessionConfigError);
  });

  it("ignores X-Forwarded-* headers by default and honors them only when CONSOLE_TRUST_PROXY_HEADERS=true (M8)", () => {
    const spoofedReq = new Request("http://console.internal:3000/portal/v1.a.b/", {
      headers: {
        Host: "console.internal:3000",
        "X-Forwarded-Proto": "https",
        "X-Forwarded-Host": "evil.attacker.example",
      },
    });

    // Default (CONSOLE_TRUST_PROXY_HEADERS unset/false): ignores X-Forwarded-Host & X-Forwarded-Proto
    expect(resolvePortalProxyOrigin(spoofedReq, {})).toBe("http://console.internal:3000");
    expect(
      resolvePortalProxyOrigin(spoofedReq, { CONSOLE_TRUST_PROXY_HEADERS: "false" }),
    ).toBe("http://console.internal:3000");

    // Opt-in CONSOLE_TRUST_PROXY_HEADERS=true honors forwarded headers
    expect(
      resolvePortalProxyOrigin(spoofedReq, { CONSOLE_TRUST_PROXY_HEADERS: "true" }),
    ).toBe("https://evil.attacker.example");

    // Explicit CONSOLE_PUBLIC_ORIGIN always takes precedence over forwarded headers
    expect(
      resolvePortalProxyOrigin(spoofedReq, {
        CONSOLE_TRUST_PROXY_HEADERS: "true",
        CONSOLE_PUBLIC_ORIGIN: "https://console.acme.example",
      }),
    ).toBe("https://console.acme.example");
  });
});
