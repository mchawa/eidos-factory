import { describe, expect, it } from "vitest";
import {
  createOperatorSessionCookie,
  destroyOperatorSessionCookie,
  getOperatorSession,
  requireOperatorSession,
  verifyOperatorToken,
} from "../app/lib/session.server";

describe("Operator session security (INV-CONSOLE-WEB-NO-TOKEN-EXPOSURE)", () => {
  // INV-CONSOLE-WEB-NO-TOKEN-EXPOSURE
  it("test_session_cookie_security_and_no_token_exposure", async () => {
    const token = "super-secret-factory-api-token-xyz987";
    const env: NodeJS.ProcessEnv = {
      NODE_ENV: "production",
      FACTORY_API_TOKEN: token,
      CONSOLE_SESSION_SECRET: "session-signing-secret-at-least-32-chars",
    };

    // Constant-time verification fails closed on wrong/empty/unset tokens
    expect(verifyOperatorToken(token, env)).toBe(true);
    expect(verifyOperatorToken("wrong-token", env)).toBe(false);
    expect(verifyOperatorToken("   ", env)).toBe(false);
    expect(verifyOperatorToken(token, { FACTORY_API_TOKEN: "   " })).toBe(false);

    // Session cookie enforces HttpOnly, SameSite=Strict, Secure and NEVER embeds FACTORY_API_TOKEN
    const setCookie = await createOperatorSessionCookie("marwan@ops", env);
    expect(setCookie).toContain("HttpOnly");
    expect(setCookie).toContain("SameSite=Strict");
    expect(setCookie).toContain("Secure");
    expect(setCookie).not.toContain(token);
    expect(decodeURIComponent(setCookie)).not.toContain(token);

    // Round-trip reading the signed cookie restores actor without exposing any token field
    const cookiePair = setCookie.split(";")[0] ?? "";
    const req = new Request("http://console.local/tickets", {
      headers: { Cookie: cookiePair },
    });
    const session = await getOperatorSession(req, env);
    expect(session).not.toBeNull();
    expect(session?.actor).toBe("marwan@ops");
    expect(JSON.stringify(session)).not.toContain(token);

    // Unauthenticated requireOperatorSession redirects to /login?next=...
    const unauthReq = new Request("http://console.local/approvals?tab=1");
    await expect(requireOperatorSession(unauthReq, env)).rejects.toMatchObject({
      status: 302,
    });

    // Optional forward-auth trusted proxy header works when explicitly configured
    const proxyEnv: NodeJS.ProcessEnv = { ...env, CONSOLE_TRUSTED_USER_HEADER: "X-Forwarded-User" };
    const proxyReq = new Request("http://console.local/", {
      headers: { "X-Forwarded-User": "alice@corp" },
    });
    const proxySession = await getOperatorSession(proxyReq, proxyEnv);
    expect(proxySession?.actor).toBe("alice@corp");

    // Destroying session clears cookie
    const destroyed = await destroyOperatorSessionCookie(req, env);
    expect(destroyed).toContain("__eidos_factory_console_session=;");
    expect(destroyed).toContain("Expires=Thu, 01 Jan 1970 00:00:00 GMT");
  });

  it("fails closed when signing secrets are missing or too short", async () => {
    const emptyEnv: NodeJS.ProcessEnv = { NODE_ENV: "production" };
    await expect(createOperatorSessionCookie("ops", emptyEnv)).rejects.toThrow(/CONSOLE_SESSION_SECRET/);
    const req = new Request("http://console.local/", {
      headers: { Cookie: "__eidos_factory_console_session=forged" },
    });
    expect(await getOperatorSession(req, emptyEnv)).toBeNull();
    const clearHeader = await destroyOperatorSessionCookie(req, emptyEnv);
    expect(clearHeader).toContain("Expires=Thu, 01 Jan 1970 00:00:00 GMT");
    expect(clearHeader).toContain("Secure");

    // Explicit short CONSOLE_SESSION_SECRET (<16 chars) fails closed instead of silently falling back
    const shortSecretEnv: NodeJS.ProcessEnv = {
      FACTORY_API_TOKEN: "valid-token",
      CONSOLE_SESSION_SECRET: "too-short",
    };
    await expect(createOperatorSessionCookie("ops", shortSecretEnv)).rejects.toThrow(/CONSOLE_SESSION_SECRET/);
    expect(await getOperatorSession(req, shortSecretEnv)).toBeNull();
  });

  // INV-CONSOLE-WEB-TRUSTED-PROXY-SECRET
  it("test_trusted_proxy_secret_enforces_constant_time_fail_closed", async () => {
    const env: NodeJS.ProcessEnv = {
      NODE_ENV: "production",
      FACTORY_API_TOKEN: "tok-abc",
      CONSOLE_SESSION_SECRET: "session-signing-secret-at-least-32-chars",
      CONSOLE_TRUSTED_USER_HEADER: "X-Forwarded-User",
      CONSOLE_TRUSTED_PROXY_SECRET: "proxy-shared-secret-value",
    };

    // Missing or wrong proxy secret header must reject spoofed X-Forwarded-User
    const spoofedNoSecret = new Request("http://console.local/", {
      headers: { "X-Forwarded-User": "admin@corp" },
    });
    expect(await getOperatorSession(spoofedNoSecret, env)).toBeNull();

    const spoofedWrongSecret = new Request("http://console.local/", {
      headers: {
        "X-Forwarded-User": "admin@corp",
        "X-Console-Proxy-Secret": "wrong-secret",
      },
    });
    expect(await getOperatorSession(spoofedWrongSecret, env)).toBeNull();

    // Matching shared secret accepts forwarded operator identity
    const validProxyReq = new Request("http://console.local/", {
      headers: {
        "X-Forwarded-User": "alice@corp",
        "X-Console-Proxy-Secret": "proxy-shared-secret-value",
      },
    });
    const session = await getOperatorSession(validProxyReq, env);
    expect(session?.actor).toBe("alice@corp");

    // Custom CONSOLE_TRUSTED_PROXY_HEADER name is honored
    const customEnv: NodeJS.ProcessEnv = { ...env, CONSOLE_TRUSTED_PROXY_HEADER: "X-Internal-Gateway-Secret" };
    const customReq = new Request("http://console.local/", {
      headers: {
        "X-Forwarded-User": "bob@corp",
        "X-Internal-Gateway-Secret": "proxy-shared-secret-value",
      },
    });
    expect((await getOperatorSession(customReq, customEnv))?.actor).toBe("bob@corp");

    // Whitespace-only CONSOLE_TRUSTED_PROXY_HEADER falls back to default X-Console-Proxy-Secret without throwing
    const blankHeaderEnv: NodeJS.ProcessEnv = { ...env, CONSOLE_TRUSTED_PROXY_HEADER: "   " };
    expect((await getOperatorSession(validProxyReq, blankHeaderEnv))?.actor).toBe("alice@corp");
  });
});
