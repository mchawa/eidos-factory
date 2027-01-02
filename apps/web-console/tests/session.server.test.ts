import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiIndexError, rethrowIfAuthError } from "../app/lib/api.server";
import {
  assertProductionStartupConfig,
  assertSameOriginMutation,
  assertSessionSecretConfigured,
  clearSessionCookie,
  clearSessionCookies,
  createSessionCookie,
  HOST_SESSION_COOKIE_NAME,
  isSessionSecretConfigured,
  readAdminSession,
  requireAdminSession,
  SESSION_COOKIE_NAME,
  SessionConfigError,
  toPublicSessionInfo,
} from "../app/lib/session.server";
import { safeNextPath } from "../app/lib/validation";
import { loader as layoutLoader } from "../app/routes/console-layout";
import { action as loginAction, loader as loginLoader } from "../app/routes/login";
import { action as logoutAction, loader as logoutLoader } from "../app/routes/logout";
import { buildDeveloperPullSnippet, buildEidosYamlSnippet } from "../app/routes/repos";

const VALID_SECRET = "web-console-test-session-secret-0123456789";
const TEST_ADMIN_TOKEN = "eidos_ak_test_admin_credential_0001";

describe("Web Console AEAD session security (INV-WEB-CONSOLE-SESSION-NO-TOKEN-LEAK)", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  // INV-WEB-CONSOLE-SESSION-NO-TOKEN-LEAK
  it("test_session_cookie_security_redirect_guard_and_no_token_leak", async () => {
    const env: NodeJS.ProcessEnv = {
      NODE_ENV: "production",
      CONSOLE_SESSION_SECRET: VALID_SECRET,
    };

    // 1. Fail-closed on missing or < 32 character CONSOLE_SESSION_SECRET (startup + request)
    expect(isSessionSecretConfigured({ NODE_ENV: "production" })).toBe(false);
    expect(isSessionSecretConfigured({ CONSOLE_SESSION_SECRET: "a".repeat(31) })).toBe(false);
    expect(isSessionSecretConfigured({ CONSOLE_SESSION_SECRET: `  ${"a".repeat(31)}  ` })).toBe(
      false,
    );
    expect(() => assertSessionSecretConfigured({ CONSOLE_SESSION_SECRET: "short-secret" })).toThrow(
      SessionConfigError,
    );
    expect(() =>
      assertProductionStartupConfig(
        { NODE_ENV: "production", CONSOLE_SESSION_SECRET: "too-short" },
        ["node", "./server.mjs", "./build/server/index.js"],
      ),
    ).toThrow(SessionConfigError);

    expect(() =>
      requireAdminSession(new Request("http://console.local/"), {
        CONSOLE_SESSION_SECRET: "too-short",
      }),
    ).toThrowError();
    try {
      requireAdminSession(new Request("http://console.local/"), {
        CONSOLE_SESSION_SECRET: "too-short",
      });
    } catch (res) {
      expect(res).toBeInstanceOf(Response);
      expect((res as Response).status).toBe(503);
    }

    // 2. Stateless AEAD HKDF-SHA256 + AES-256-GCM cookie: fresh salt & 12-byte IV, __Host- prefix when Secure, HttpOnly, SameSite=Strict
    const nowMs = Date.parse("2026-12-30T12:00:00Z");
    const cookieA = createSessionCookie(
      { token: TEST_ADMIN_TOKEN, actor: "ops@acme", ttlSeconds: 3600, nowMs },
      env,
    );
    const cookieB = createSessionCookie(
      { token: TEST_ADMIN_TOKEN, actor: "ops@acme", ttlSeconds: 3600, nowMs },
      env,
    );
    expect(cookieA).toContain(`${HOST_SESSION_COOKIE_NAME}=v1.`);
    expect(cookieA).toContain("HttpOnly");
    expect(cookieA).toContain("SameSite=Strict");
    expect(cookieA).toContain("Secure");
    expect(cookieA).not.toContain(TEST_ADMIN_TOKEN);
    expect(decodeURIComponent(cookieA)).not.toContain(TEST_ADMIN_TOKEN);

    // Fresh salt & 12-byte IV on every call -> ciphertexts must differ
    const pairA = cookieA.split(";")[0] ?? "";
    const pairB = cookieB.split(";")[0] ?? "";
    expect(pairA).not.toBe(pairB);
    const segmentsA = pairA.slice(`${HOST_SESSION_COOKIE_NAME}=`.length).split(".");
    expect(segmentsA).toHaveLength(5);
    expect(Buffer.from(segmentsA[1] ?? "", "base64url").length).toBe(16); // HKDF salt
    expect(Buffer.from(segmentsA[2] ?? "", "base64url").length).toBe(12); // AES-GCM 12-byte IV
    expect(Buffer.from(segmentsA[4] ?? "", "base64url").length).toBe(16); // AES-GCM auth tag

    // CONSOLE_COOKIE_SECURE=false disables Secure flag and uses non-__Host- name for local non-TLS dev
    const localCookie = createSessionCookie(
      { token: TEST_ADMIN_TOKEN, actor: "local@dev", nowMs },
      { ...env, CONSOLE_COOKIE_SECURE: "false" },
    );
    expect(localCookie).toContain(`${SESSION_COOKIE_NAME}=v1.`);
    expect(localCookie).not.toContain("; Secure");

    // 3. Round-trip decryption verifies authenticated payload & strips token for public session info
    const authedReq = new Request("http://console.local/tokens", {
      headers: { Cookie: pairA },
    });
    const session = readAdminSession(authedReq, env, nowMs + 1000);
    expect(session).not.toBeNull();
    expect(session?.actor).toBe("ops@acme");
    expect(session?.token).toBe(TEST_ADMIN_TOKEN);
    expect(session?.exp).toBe(Math.floor(nowMs / 1000) + 3600);

    const publicInfo = toPublicSessionInfo(session!);
    expect(publicInfo.actor).toBe("ops@acme");
    expect(JSON.stringify(publicInfo)).not.toContain(TEST_ADMIN_TOKEN);

    // Expired cookie fails closed
    expect(readAdminSession(authedReq, env, nowMs + 3601 * 1000)).toBeNull();

    // Tampered ciphertext / auth tag / wrong secret fails closed
    const tamperedPair = `${HOST_SESSION_COOKIE_NAME}=${segmentsA[0]}.${segmentsA[1]}.${segmentsA[2]}.${segmentsA[3]}X.${segmentsA[4]}`;
    expect(
      readAdminSession(
        new Request("http://console.local/", { headers: { Cookie: tamperedPair } }),
        env,
        nowMs + 1000,
      ),
    ).toBeNull();
    expect(
      readAdminSession(
        authedReq,
        { NODE_ENV: "production", CONSOLE_SESSION_SECRET: "different-secret-0123456789abcdefgh" },
        nowMs + 1000,
      ),
    ).toBeNull();

    // Cookie-tossing defense (H15): first-match-wins prevents trailing sibling-subdomain cookie override
    const tossedHeader = `${pairA}; ${HOST_SESSION_COOKIE_NAME}=v1.tampered.cookie.value.tag`;
    const firstMatchSession = readAdminSession(
      new Request("http://console.local/", { headers: { Cookie: tossedHeader } }),
      env,
      nowMs + 1000,
    );
    expect(firstMatchSession?.actor).toBe("ops@acme");

    // __Host- cookie takes precedence over a tossed legacy cookie; legacy-only cookie still works during upgrade
    const legacyPair = localCookie.split(";")[0] ?? "";
    expect(
      readAdminSession(
        new Request("http://console.local/", { headers: { Cookie: `${legacyPair}; ${pairA}` } }),
        env,
        nowMs + 1000,
      )?.actor,
    ).toBe("ops@acme");
    expect(
      readAdminSession(
        new Request("http://console.local/", { headers: { Cookie: legacyPair } }),
        env,
        nowMs + 1000,
      )?.actor,
    ).toBe("local@dev");

    // 4. POST-only same-origin /logout clears BOTH __Host- and legacy cookies with Expires=Thu, 01 Jan 1970 00:00:00 GMT
    const prevSecret = process.env.CONSOLE_SESSION_SECRET;
    const prevSecure = process.env.CONSOLE_COOKIE_SECURE;
    process.env.CONSOLE_SESSION_SECRET = VALID_SECRET;
    process.env.CONSOLE_COOKIE_SECURE = "true";
    try {
      const getLogoutRes = await logoutLoader();
      expect(getLogoutRes.status).toBe(405);
      expect(getLogoutRes.headers.get("Allow")).toBe("POST");
      expect(getLogoutRes.headers.get("Set-Cookie")).toBeNull();

      const putLogoutRes = await logoutAction({
        request: new Request("http://console.local/logout", { method: "PUT" }),
        params: {},
        context: {},
      } as never);
      expect(putLogoutRes.status).toBe(405);

      // Cross-origin POST /logout is rejected with HTTP 403
      await expect(
        logoutAction({
          request: new Request("http://console.local/logout", {
            method: "POST",
            headers: { "Sec-Fetch-Site": "same-site", Origin: "https://docs.console.local" },
          }),
          params: {},
          context: {},
        } as never),
      ).rejects.toSatisfy((res: unknown) => res instanceof Response && res.status === 403);

      const postLogoutRes = await logoutAction({
        request: new Request("http://console.local/logout", {
          method: "POST",
          headers: { "Sec-Fetch-Site": "same-origin" },
        }),
        params: {},
        context: {},
      } as never);
      expect(postLogoutRes.status).toBe(302);
      expect(postLogoutRes.headers.get("Location")).toBe("/login");
      const cleared = postLogoutRes.headers.get("Set-Cookie") ?? "";
      expect(cleared).toContain(`${HOST_SESSION_COOKIE_NAME}=;`);
      expect(cleared).toContain(`${SESSION_COOKIE_NAME}=;`);
      expect(cleared).toContain("HttpOnly");
      expect(cleared).toContain("SameSite=Strict");
      expect(cleared).toContain("Expires=Thu, 01 Jan 1970 00:00:00 GMT");
      expect(clearSessionCookies(env)).toHaveLength(2);

      // 5. Upstream 401 and 403 auto-clear cookie and redirect to /login
      for (const status of [401, 403]) {
        let redirected: unknown;
        try {
          rethrowIfAuthError(
            new ApiIndexError("Unauthorized", status),
            new Request("http://console.local/jobs?status=failed"),
          );
        } catch (err) {
          redirected = err;
        }
        expect(redirected).toBeInstanceOf(Response);
        const resp = redirected as Response;
        expect(resp.status).toBe(302);
        expect(resp.headers.get("Location")).toBe("/login?next=%2Fjobs%3Fstatus%3Dfailed");
        expect(resp.headers.get("Set-Cookie")).toContain(
          "Expires=Thu, 01 Jan 1970 00:00:00 GMT",
        );
      }

      // Console layout loader never exposes session token to client JS and clears cookie on upstream 401
      vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            repos_total: 2,
            repos_enabled: 2,
            repos_indexed: 2,
            snapshots_total: 4,
            jobs_queued: 0,
            jobs_running: 0,
            jobs_failed: 0,
            tokens_active: 1,
            storage: { backend: "s3", healthy: true, bucket: "eidos-snapshots" },
            embed_service: { enabled: true, configured: true, healthy: true, ready: true },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );
      const validCookie = createSessionCookie({ token: TEST_ADMIN_TOKEN, actor: "ops@acme" });
      const layoutData = await layoutLoader({
        request: new Request("http://console.local/", {
          headers: { Cookie: validCookie.split(";")[0] ?? "" },
        }),
        params: {},
        context: {},
      } as never);
      expect(layoutData.actor).toBe("ops@acme");
      expect(JSON.stringify(layoutData)).not.toContain(TEST_ADMIN_TOKEN);

      // Revoked token -> upstream 401 -> layoutLoader auto-clears cookie & redirects to /login
      vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
        new Response(JSON.stringify({ error: "Token revoked" }), { status: 401 }),
      );
      let layoutAuthRedirect: unknown;
      try {
        await layoutLoader({
          request: new Request("http://console.local/tokens", {
            headers: { Cookie: validCookie.split(";")[0] ?? "" },
          }),
          params: {},
          context: {},
        } as never);
      } catch (err) {
        layoutAuthRedirect = err;
      }
      expect(layoutAuthRedirect).toBeInstanceOf(Response);
      expect((layoutAuthRedirect as Response).status).toBe(302);
      expect((layoutAuthRedirect as Response).headers.get("Location")).toBe(
        "/login?next=%2Ftokens",
      );
      expect((layoutAuthRedirect as Response).headers.get("Set-Cookie")).toContain(
        "Expires=Thu, 01 Jan 1970 00:00:00 GMT",
      );
    } finally {
      if (prevSecret === undefined) delete process.env.CONSOLE_SESSION_SECRET;
      else process.env.CONSOLE_SESSION_SECRET = prevSecret;
      if (prevSecure === undefined) delete process.env.CONSOLE_COOKIE_SECURE;
      else process.env.CONSOLE_COOKIE_SECURE = prevSecure;
    }

    // 6. Open-redirect guard re-checks `//` after `new URL(...)` normalization
    expect(safeNextPath(null)).toBe("/");
    expect(safeNextPath("")).toBe("/");
    expect(safeNextPath("https://evil.example/phish")).toBe("/");
    expect(safeNextPath("//evil.example/phish")).toBe("/");
    expect(safeNextPath("/\\evil.example/phish")).toBe("/");
    expect(safeNextPath("/.//evil.example")).toBe("/");
    expect(safeNextPath("/..//evil.example")).toBe("/");
    expect(safeNextPath("/a/..//evil.example")).toBe("/");
    expect(safeNextPath("/%2e//evil.example")).toBe("/");
    expect(safeNextPath("/%2e%2e//evil.example")).toBe("/");
    expect(safeNextPath("/\t/evil.example")).toBe("/");
    expect(safeNextPath("/jobs\r\nSet-Cookie: bad=1")).toBe("/");
    expect(safeNextPath("/login")).toBe("/");
    expect(safeNextPath("/LOGIN?next=/tokens")).toBe("/");
    expect(safeNextPath("/logout")).toBe("/");
    expect(safeNextPath("/jobs?status=failed#row-4")).toBe("/jobs?status=failed#row-4");
    expect(safeNextPath("/tokens")).toBe("/tokens");
    expect(safeNextPath("/settings")).toBe("/settings");

    // 7. Developer eidos/eidos.yaml and pull snippets use placeholders only and safely escape URLs
    const yaml = buildEidosYamlSnippet("https://index.acme.internal/", 42);
    expect(yaml).toContain('remote_url: "https://index.acme.internal"');
    expect(yaml).toContain("repo_id: 42");
    expect(yaml).toContain("auto_seed: true");
    expect(yaml).toContain("remote_embed_docs: false");
    expect(yaml).not.toContain(TEST_ADMIN_TOKEN);

    const hostileYaml = buildEidosYamlSnippet(
      'https://index.acme.internal/a"b\\c\n  injected: true',
      7,
    );
    expect(hostileYaml.split("\n")).toHaveLength(8);
    expect(hostileYaml).toContain(
      '    remote_url: "https://index.acme.internal/a\\"b\\\\c\\n  injected: true"',
    );

    const pullSnippet = buildDeveloperPullSnippet();
    expect(pullSnippet).toContain("EIDOS_INDEX_REMOTE_TOKEN");
    expect(pullSnippet).toContain("eidos index pull");
    expect(pullSnippet).not.toContain(TEST_ADMIN_TOKEN);

    expect(clearSessionCookie(env)).toContain("Expires=Thu, 01 Jan 1970 00:00:00 GMT");
  });

  it("login loader and action verify tokens directly against api-index and fail closed when misconfigured", async () => {
    const prevSecret = process.env.CONSOLE_SESSION_SECRET;
    const prevApiUrl = process.env.API_INDEX_URL;
    process.env.API_INDEX_URL = "http://api-index.test:8081";

    try {
      // Missing secret -> loginLoader reports secretConfigured=false, loginAction fails closed with 503
      delete process.env.CONSOLE_SESSION_SECRET;
      const unconfigured = await loginLoader({
        request: new Request("http://console.local/login?next=/tokens"),
        params: {},
        context: {},
      } as never);
      expect(unconfigured.secretConfigured).toBe(false);
      expect(unconfigured.next).toBe("/tokens");

      const fdFailClosed = new FormData();
      fdFailClosed.set("actor", "ops");
      fdFailClosed.set("token", TEST_ADMIN_TOKEN);
      const failClosedRes = await loginAction({
        request: new Request("http://console.local/login", { method: "POST", body: fdFailClosed }),
        params: {},
        context: {},
      } as never);
      expect(failClosedRes.status).toBe(503);

      // Configured secret -> invalid token returns 401
      process.env.CONSOLE_SESSION_SECRET = VALID_SECRET;
      vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
        new Response(JSON.stringify({ error: "Invalid token" }), { status: 401 }),
      );
      const fdBad = new FormData();
      fdBad.set("actor", "ops");
      fdBad.set("token", "wrong-token");
      fdBad.set("next", "//evil.example");
      const badRes = await loginAction({
        request: new Request("http://console.local/login", {
          method: "POST",
          headers: { Origin: "http://console.local" },
          body: fdBad,
        }),
        params: {},
        context: {},
      } as never);
      expect(badRes.status).toBe(401);

      // L-WEB-2: Non-Latin-1 / non-ASCII token returns HTTP 400 invalid token instead of 503 ByteString TypeError
      const fetchSpy = vi.spyOn(globalThis, "fetch");
      fetchSpy.mockClear();
      const fdNonAscii = new FormData();
      fdNonAscii.set("actor", "ops");
      fdNonAscii.set("token", "eidos_ak_☃_invalid");
      const nonAsciiRes = await loginAction({
        request: new Request("http://console.local/login", {
          method: "POST",
          headers: { Origin: "http://console.local" },
          body: fdNonAscii,
        }),
        params: {},
        context: {},
      } as never);
      expect(nonAsciiRes.status).toBe(400);
      expect(fetchSpy).not.toHaveBeenCalled();

      // Valid admin token returns 302 with AEAD HttpOnly cookie and sanitized next path
      fetchSpy.mockResolvedValueOnce(
        new Response(JSON.stringify({ repos_total: 1 }), { status: 200 }),
      );
      const fdGood = new FormData();
      fdGood.set("actor", "marwan@ops");
      fdGood.set("token", TEST_ADMIN_TOKEN);
      fdGood.set("next", "/jobs?status=running");
      const okRes = await loginAction({
        request: new Request("http://console.local/login", {
          method: "POST",
          headers: { Origin: "http://console.local" },
          body: fdGood,
        }),
        params: {},
        context: {},
      } as never);
      expect(okRes.status).toBe(302);
      expect(okRes.headers.get("Location")).toBe("/jobs?status=running");
      const cookie = okRes.headers.get("Set-Cookie") ?? "";
      expect(cookie).toContain("HttpOnly");
      expect(cookie).toContain("SameSite=Strict");
      expect(cookie).not.toContain(TEST_ADMIN_TOKEN);
    } finally {
      if (prevSecret === undefined) delete process.env.CONSOLE_SESSION_SECRET;
      else process.env.CONSOLE_SESSION_SECRET = prevSecret;
      if (prevApiUrl === undefined) delete process.env.API_INDEX_URL;
      else process.env.API_INDEX_URL = prevApiUrl;
    }
  });

  it("enforces exact same-origin CSRF checks via Sec-Fetch-Site or Origin (H15)", () => {
    const prodEnv: NodeJS.ProcessEnv = {
      NODE_ENV: "production",
      CONSOLE_PUBLIC_ORIGIN: "https://console.acme.internal",
    };

    // Allowed: Sec-Fetch-Site: same-origin or exact matching Origin
    expect(() =>
      assertSameOriginMutation(
        new Request("http://web-console:3000/tokens", {
          method: "POST",
          headers: { "Sec-Fetch-Site": "same-origin" },
        }),
        prodEnv,
      ),
    ).not.toThrow();

    expect(() =>
      assertSameOriginMutation(
        new Request("http://web-console:3000/tokens", {
          method: "POST",
          headers: { Origin: "https://console.acme.internal" },
        }),
        prodEnv,
      ),
    ).not.toThrow();

    // Rejected (403): missing headers, sibling subdomain (same-site), cross-site, wrong Origin, Origin: null
    const badRequests = [
      new Request("http://web-console:3000/tokens", { method: "POST" }),
      new Request("http://web-console:3000/tokens", {
        method: "POST",
        headers: { "Sec-Fetch-Site": "same-site", Origin: "https://docs.acme.internal" },
      }),
      new Request("http://web-console:3000/tokens", {
        method: "POST",
        headers: { "Sec-Fetch-Site": "cross-site", Origin: "https://evil.example" },
      }),
      new Request("http://web-console:3000/tokens", {
        method: "POST",
        headers: { Origin: "https://docs.acme.internal" },
      }),
      new Request("http://web-console:3000/tokens", {
        method: "POST",
        headers: { "Sec-Fetch-Site": "same-origin", Origin: "null" },
      }),
      new Request("http://web-console:3000/tokens", {
        method: "POST",
        headers: { Origin: "http://console.acme.internal" },
      }),
    ];

    for (const req of badRequests) {
      let caught: unknown;
      try {
        assertSameOriginMutation(req, prodEnv);
      } catch (err) {
        caught = err;
      }
      expect(caught).toBeInstanceOf(Response);
      expect((caught as Response).status).toBe(403);
    }
  });
});
