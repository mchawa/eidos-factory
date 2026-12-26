import { describe, expect, it } from "vitest";
import { safeNextPath } from "../app/routes/login";
import { action as blastRadiusAction } from "../app/routes/api.blast-radius";
import { createOperatorSessionCookie } from "../app/lib/session.server";

describe("Login safeNextPath open-redirect protection", () => {
  it("normalizes unsafe redirect targets to root while preserving valid relative console paths", () => {
    expect(safeNextPath(null)).toBe("/");
    expect(safeNextPath("")).toBe("/");
    expect(safeNextPath("https://evil.example/phish")).toBe("/");
    expect(safeNextPath("//evil.example/phish")).toBe("/");
    expect(safeNextPath("/\\evil.example/phish")).toBe("/");
    expect(safeNextPath("/tickets\\..\\evil")).toBe("/");
    expect(safeNextPath("/.//evil.example")).toBe("/");
    expect(safeNextPath("/..//evil.example")).toBe("/");
    expect(safeNextPath("/a/..//evil.example")).toBe("/");
    expect(safeNextPath("/%2e//evil.example")).toBe("/");
    expect(safeNextPath("/%2e%2e//evil.example")).toBe("/");
    expect(safeNextPath("/\t/evil.example")).toBe("/");
    expect(safeNextPath("/tickets\r\nSet-Cookie: bad=1")).toBe("/");
    expect(safeNextPath("/login")).toBe("/");
    expect(safeNextPath("/LOGIN")).toBe("/");
    expect(safeNextPath("/Login?next=/tickets")).toBe("/");
    expect(safeNextPath("/login?next=/tickets")).toBe("/");
    expect(safeNextPath("/logout")).toBe("/");
    expect(safeNextPath("/LOGOUT")).toBe("/");

    expect(safeNextPath("/tickets?state=building#row-1")).toBe("/tickets?state=building#row-1");
    expect(safeNextPath("/approvals")).toBe("/approvals");
    expect(safeNextPath("/tickets/104")).toBe("/tickets/104");
  });
});

describe("api.blast-radius action payload validation", () => {
  it("rejects null, array, string, and out-of-range numeric payloads with HTTP 400", async () => {
    const prevToken = process.env.FACTORY_API_TOKEN;
    const prevSecret = process.env.CONSOLE_SESSION_SECRET;
    process.env.FACTORY_API_TOKEN = "test-api-token";
    process.env.CONSOLE_SESSION_SECRET = "test-session-secret-at-least-32-chars";
    try {
      const setCookie = await createOperatorSessionCookie("qa@ops");
      const cookie = setCookie.split(";")[0] ?? "";
      for (const payload of [
        "null",
        "[]",
        '"hello"',
        JSON.stringify({ target: "   " }),
        JSON.stringify({ target: "CMP-A", depth: 0 }),
        JSON.stringify({ target: "CMP-A", depth: 99 }),
        JSON.stringify({ target: "CMP-A", depth: 2.5 }),
        JSON.stringify({ target: "CMP-A", depth: 2, repo_id: -1 }),
      ]) {
        const req = new Request("http://console.local/api/blast-radius", {
          method: "POST",
          headers: { "Content-Type": "application/json", Cookie: cookie },
          body: payload,
        });
        const res = await blastRadiusAction({ request: req, params: {}, context: {} } as never);
        expect(res.status).toBe(400);
      }
    } finally {
      if (prevToken === undefined) delete process.env.FACTORY_API_TOKEN;
      else process.env.FACTORY_API_TOKEN = prevToken;
      if (prevSecret === undefined) delete process.env.CONSOLE_SESSION_SECRET;
      else process.env.CONSOLE_SESSION_SECRET = prevSecret;
    }
  });
});
