import http from "node:http";
import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { afterEach, describe, expect, it } from "vitest";

import {
  CONSOLE_SECURITY_HEADERS,
  createConsoleRequestHandler,
  redactPortalLogPath,
} from "../server.mjs";

const serversToClose: http.Server[] = [];
const tempDirsToRemove: string[] = [];

afterEach(async () => {
  while (serversToClose.length > 0) {
    const srv = serversToClose.pop()!;
    await new Promise<void>((resolve) => srv.close(() => resolve()));
  }
  while (tempDirsToRemove.length > 0) {
    const dir = tempDirsToRemove.pop()!;
    await fs.rm(dir, { recursive: true, force: true });
  }
});

describe("Custom web-console server (server.mjs) — H14 portal ticket log redaction & H16 security headers", () => {
  it("redacts signed capability tickets in /portal/:ticket paths and scrubs control chars", () => {
    const ticket = "v1.eyJ2IjoxLCJyIjoxLCJleHAiOjE5OTk5OTk5OTl9.s3cr3t_s1gn4tur3";
    expect(redactPortalLogPath(`/portal/${ticket}/`)).toBe("/portal/[REDACTED]/");
    expect(redactPortalLogPath(`/portal/${ticket}/assets/app-1234.js?v=1`)).toBe(
      "/portal/[REDACTED]/assets/app-1234.js?v=1",
    );
    expect(redactPortalLogPath(`/portal/${ticket}`)).toBe("/portal/[REDACTED]");
    expect(redactPortalLogPath(`/PORTAL/${ticket}/index.html`)).toBe("/portal/[REDACTED]/index.html");
    expect(redactPortalLogPath(`/%70ortal/${ticket}/index.html`)).toBe(
      "/%70ortal/[REDACTED]/index.html",
    );
    const crlfRedacted = redactPortalLogPath(`/portal/${ticket}\r\nFAKE LOG`);
    expect(crlfRedacted).toBe("/portal/[REDACTED] LOG");
    expect(crlfRedacted).not.toContain("\r");
    expect(crlfRedacted).not.toContain("\n");
    expect(redactPortalLogPath(`/portal/${ticket}/`)).not.toContain("s3cr3t_s1gn4tur3");
    expect(redactPortalLogPath(`/portal/${ticket}/`)).not.toContain("eyJ2Ijox");

    // Non-portal console paths stay legible
    expect(redactPortalLogPath("/repos/1/portal?branch=main")).toBe("/repos/1/portal?branch=main");
    expect(redactPortalLogPath("/tokens?status=active&page=2")).toBe("/tokens?status=active&page=2");
  });

  it("sets global security + no-store headers on console routes, preserves /portal/* headers, serves immutable /assets/*, and redacts portal logs", async () => {
    const tmpDir = await fs.mkdtemp(path.join(os.tmpdir(), "eidos-web-console-srv-"));
    tempDirsToRemove.push(tmpDir);
    await fs.mkdir(path.join(tmpDir, "assets"), { recursive: true });
    await fs.mkdir(path.join(tmpDir, ".vite"), { recursive: true });
    await fs.writeFile(path.join(tmpDir, "assets", "app-abc123.js"), "console.log('ok');", "utf8");
    await fs.writeFile(path.join(tmpDir, ".vite", "manifest.json"), '{"secret":true}', "utf8");
    await fs.writeFile(path.join(tmpDir, "favicon.ico"), "ico", "utf8");

    const logs: string[] = [];
    const mockRrListener: http.RequestListener = (req, res) => {
      const reqUrl = req.url ?? "/";
      if (reqUrl === "/healthz") {
        res.writeHead(200, { "Content-Type": "application/json" });
        res.end(JSON.stringify({ status: "ok", service: "eidos-factory-web-console" }));
        return;
      }
      if (reqUrl === "/login") {
        res.writeHead(200, { "Content-Type": "text/html; charset=utf-8" });
        res.end("<!doctype html><html><body>Login</body></html>");
        return;
      }
      if (reqUrl.startsWith("/portal/")) {
        if (reqUrl.endsWith(".js")) {
          res.writeHead(200, {
            "Content-Type": "application/javascript; charset=utf-8",
            "Cache-Control": "private, max-age=31536000, immutable",
          });
          res.end("window.portal=1;");
          return;
        }
        res.writeHead(200, {
          "Content-Type": "text/html; charset=utf-8",
          "Content-Security-Policy": "sandbox allow-scripts; default-src 'none'; frame-ancestors 'none'",
          "X-Frame-Options": "DENY",
          "Cache-Control": "private, no-store",
        });
        res.end("<!doctype html><html><body>Portal</body></html>");
        return;
      }
      res.writeHead(404, { "Content-Type": "text/plain; charset=utf-8" });
      res.end("Not Found");
    };

    const handler = createConsoleRequestHandler({
      requestListener: mockRrListener,
      assetsBuildDirectory: tmpDir,
      publicDirectory: null,
      log: (line) => logs.push(line),
    });

    const server = http.createServer((req, res) => {
      void handler(req, res);
    });
    serversToClose.push(server);

    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", () => resolve()));
    const address = server.address();
    if (!address || typeof address === "string") {
      throw new Error("Expected ephemeral TCP port");
    }
    const baseUrl = `http://127.0.0.1:${address.port}`;

    // 1. Console HTML route receives full security + Cache-Control: no-store headers
    const loginRes = await fetch(`${baseUrl}/login`);
    expect(loginRes.status).toBe(200);
    for (const [k, v] of Object.entries(CONSOLE_SECURITY_HEADERS)) {
      expect(loginRes.headers.get(k)).toBe(v);
    }

    // 2. /healthz works with security headers
    const healthRes = await fetch(`${baseUrl}/healthz`);
    expect(healthRes.status).toBe(200);
    expect(await healthRes.json()).toEqual({ status: "ok", service: "eidos-factory-web-console" });
    expect(healthRes.headers.get("X-Content-Type-Options")).toBe("nosniff");
    expect(healthRes.headers.get("Cache-Control")).toBe("no-store");

    // 3. /assets/* served with immutable cache control and nosniff; dotfiles (.vite) blocked
    const assetRes = await fetch(`${baseUrl}/assets/app-abc123.js`);
    expect(assetRes.status).toBe(200);
    expect(assetRes.headers.get("Cache-Control")).toBe("public, max-age=31536000, immutable");
    expect(assetRes.headers.get("X-Content-Type-Options")).toBe("nosniff");
    expect(await assetRes.text()).toBe("console.log('ok');");

    const dotfileRes = await fetch(`${baseUrl}/.vite/manifest.json`);
    expect(dotfileRes.status).toBe(404);

    // 4. /portal/:ticket/* preserves portal-proxy.ts CSP & Cache-Control and NEVER logs raw ticket
    const rawTicket = "v1.eyJ2IjoxLCJyIjo0Mn0.SUPER_SECRET_TICKET_SIG";
    const portalHtmlRes = await fetch(`${baseUrl}/portal/${rawTicket}/`);
    expect(portalHtmlRes.status).toBe(200);
    expect(portalHtmlRes.headers.get("Content-Security-Policy")).toBe(
      "sandbox allow-scripts; default-src 'none'; frame-ancestors 'none'",
    );
    expect(portalHtmlRes.headers.get("Cache-Control")).toBe("private, no-store");

    const portalAssetRes = await fetch(`${baseUrl}/portal/${rawTicket}/assets/portal.js`);
    expect(portalAssetRes.status).toBe(200);
    expect(portalAssetRes.headers.get("Cache-Control")).toBe(
      "private, max-age=31536000, immutable",
    );
    expect(portalAssetRes.headers.get("Content-Security-Policy")).toBeNull();

    const joinedLogs = logs.join("\n");
    expect(joinedLogs).toContain("GET /portal/[REDACTED]/ 200");
    expect(joinedLogs).toContain("GET /portal/[REDACTED]/assets/portal.js 200");
    expect(joinedLogs).not.toContain("SUPER_SECRET_TICKET_SIG");
    expect(joinedLogs).not.toContain("eyJ2IjoxLCJyIjo0Mn0");
  });
});
