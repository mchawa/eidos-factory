/**
 * Hardened production Node HTTP server for apps/web-console (CNT-WEB-CONSOLE).
 *
 * Replaces stock `react-router-serve` (and its unredacted `morgan("tiny")` access logger) with:
 * - Zero extra runtime dependencies beyond Node built-ins + `@react-router/node`
 * - Strict portal capability ticket log redaction (`/portal/[^/?#\s]+` -> `/portal/[REDACTED]`)
 * - Global security & `Cache-Control: no-store` headers on console HTML/data responses while
 *   preserving `portal-proxy.ts` headers on `/portal/*` and immutable caching on `/assets/*`
 * - Full compatibility with `USER 1000:1000` and `readOnlyRootFilesystem: true`
 */
import fs from "node:fs";
import fsp from "node:fs/promises";
import http from "node:http";
import path from "node:path";
import url from "node:url";
import { createRequestListener } from "@react-router/node";

const PORTAL_TICKET_PATH_RE = /\/portal\/[^/?#\s]+/gi;
const PORTAL_TICKET_TOKEN_RE = /v1\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}/g;
const CONTROL_CHARS_RE = /[\x00-\x1f\x7f]/g;

export const CONSOLE_SECURITY_HEADERS = Object.freeze({
  "X-Frame-Options": "DENY",
  "Content-Security-Policy": "frame-ancestors 'none'",
  "X-Content-Type-Options": "nosniff",
  "Referrer-Policy": "no-referrer",
  "Cache-Control": "no-store",
});

const MIME_TYPES = new Map([
  [".js", "application/javascript; charset=utf-8"],
  [".mjs", "application/javascript; charset=utf-8"],
  [".css", "text/css; charset=utf-8"],
  [".json", "application/json; charset=utf-8"],
  [".map", "application/json; charset=utf-8"],
  [".svg", "image/svg+xml"],
  [".ico", "image/x-icon"],
  [".png", "image/png"],
  [".jpg", "image/jpeg"],
  [".jpeg", "image/jpeg"],
  [".webp", "image/webp"],
  [".woff2", "font/woff2"],
  [".woff", "font/woff"],
  [".txt", "text/plain; charset=utf-8"],
  [".xml", "application/xml; charset=utf-8"],
]);

/**
 * Redact signed capability tickets from `/portal/:ticket/...` URLs and scrub control characters
 * before writing any request access log line.
 */
export function redactPortalLogPath(rawUrl) {
  const safeInput = typeof rawUrl === "string" && rawUrl.length > 0 ? rawUrl : "/";
  const scrubbed = safeInput.replace(CONTROL_CHARS_RE, "");
  return scrubbed
    .replace(PORTAL_TICKET_PATH_RE, "/portal/[REDACTED]")
    .replace(PORTAL_TICKET_TOKEN_RE, "[REDACTED]");
}

export function isPortalPathname(pathname) {
  const lower = pathname.toLowerCase();
  return lower === "/portal" || lower.startsWith("/portal/");
}

/**
 * Set default security headers on the Node ServerResponse prior to React Router execution.
 * Node merges `res.setHeader` defaults with `res.writeHead(..., headers)` where explicit
 * route headers take precedence. For `/portal/*`, we preserve `portal-proxy.ts`'s own
 * sandbox CSP, `X-Frame-Options`, and per-asset `Cache-Control` untouched.
 */
export function applyDefaultSecurityHeaders(pathname, res) {
  if (isPortalPathname(pathname)) {
    res.setHeader("X-Content-Type-Options", "nosniff");
    res.setHeader("Referrer-Policy", "no-referrer");
    return;
  }
  for (const [name, value] of Object.entries(CONSOLE_SECURITY_HEADERS)) {
    res.setHeader(name, value);
  }
}

function safeDecodePathname(rawUrl) {
  let pathname = "/";
  try {
    pathname = new URL(rawUrl || "/", "http://localhost").pathname;
  } catch {
    return null;
  }
  let decoded;
  try {
    decoded = decodeURIComponent(pathname);
  } catch {
    return null;
  }
  if (decoded.includes("\0") || decoded.includes("\\")) {
    return null;
  }
  return decoded;
}

function resolveContainedFilePath(rootDir, relativePath) {
  if (!rootDir) return null;
  const segments = relativePath.split("/").filter(Boolean);
  if (segments.length === 0) return null;
  for (const seg of segments) {
    if (seg === "." || seg === ".." || (seg.startsWith(".") && seg !== ".well-known")) {
      return null;
    }
  }
  const resolvedRoot = path.resolve(rootDir);
  const candidate = path.resolve(resolvedRoot, ...segments);
  if (!candidate.startsWith(resolvedRoot + path.sep)) {
    return null;
  }
  return candidate;
}

async function tryServeStaticFile(req, res, filePath, { cacheControl }) {
  let stat;
  try {
    stat = await fsp.stat(filePath);
  } catch {
    return false;
  }
  if (!stat.isFile()) {
    return false;
  }

  const ext = path.extname(filePath).toLowerCase();
  const contentType = MIME_TYPES.get(ext) ?? "application/octet-stream";
  const etag = `W/"${stat.size.toString(16)}-${Math.trunc(stat.mtimeMs).toString(16)}"`;

  res.setHeader("Content-Type", contentType);
  res.setHeader("Content-Length", String(stat.size));
  res.setHeader("Cache-Control", cacheControl);
  res.setHeader("ETag", etag);
  res.setHeader("X-Content-Type-Options", "nosniff");
  res.setHeader("Referrer-Policy", "no-referrer");

  if (req.headers["if-none-match"] === etag) {
    res.writeHead(304);
    res.end();
    return true;
  }

  res.writeHead(200);
  if (req.method === "HEAD") {
    res.end();
    return true;
  }

  await new Promise((resolve) => {
    const stream = fs.createReadStream(filePath);
    stream.on("error", () => {
      if (!res.headersSent) {
        res.writeHead(500);
      }
      if (!res.writableEnded) {
        res.end();
      }
      resolve(undefined);
    });
    res.on("close", () => {
      stream.destroy();
      resolve(undefined);
    });
    stream.on("end", () => resolve(undefined));
    stream.pipe(res);
  });
  return true;
}

/**
 * Create the HTTP request listener combining static asset serving, security headers,
 * redacted access logging, and the React Router v8 SSR request listener.
 */
export function createConsoleRequestHandler({
  requestListener,
  assetsBuildDirectory,
  publicDirectory,
  log = (line) => console.log(line),
}) {
  const assetsDir = assetsBuildDirectory
    ? path.resolve(assetsBuildDirectory, "assets")
    : null;
  const clientDir = assetsBuildDirectory ? path.resolve(assetsBuildDirectory) : null;
  const pubDir = publicDirectory ? path.resolve(publicDirectory) : null;

  return async function handleHttpRequest(req, res) {
    const startMs = Date.now();
    const method = (req.method ?? "GET").replace(CONTROL_CHARS_RE, "");
    const rawUrl = req.url ?? "/";

    res.on("finish", () => {
      const elapsedMs = Date.now() - startMs;
      const safePath = redactPortalLogPath(rawUrl);
      log(`[web-console] ${method} ${safePath} ${res.statusCode} ${elapsedMs}ms`);
    });

    const decodedPathname = safeDecodePathname(rawUrl);
    if (decodedPathname === null) {
      applyDefaultSecurityHeaders("/", res);
      res.writeHead(400, { "Content-Type": "text/plain; charset=utf-8" });
      res.end("Bad Request");
      return;
    }

    if (method === "GET" || method === "HEAD") {
      if (decodedPathname.startsWith("/assets/") && assetsDir) {
        const assetFile = resolveContainedFilePath(
          assetsDir,
          decodedPathname.slice("/assets/".length),
        );
        if (assetFile) {
          const served = await tryServeStaticFile(req, res, assetFile, {
            cacheControl: "public, max-age=31536000, immutable",
          });
          if (served) return;
        }
      }

      if (
        decodedPathname !== "/" &&
        !decodedPathname.startsWith("/assets/") &&
        !isPortalPathname(decodedPathname)
      ) {
        const rel = decodedPathname.slice(1);
        if (rel !== "index.html") {
          for (const dir of [clientDir, pubDir]) {
            const candidate = resolveContainedFilePath(dir, rel);
            if (candidate) {
              const served = await tryServeStaticFile(req, res, candidate, {
                cacheControl: "public, max-age=3600",
              });
              if (served) return;
            }
          }
        }
      }
    }

    applyDefaultSecurityHeaders(decodedPathname, res);
    requestListener(req, res);
  };
}

function parsePort(raw) {
  if (raw === undefined || raw === "") return 3000;
  if (!/^\d+$/.test(String(raw).trim())) {
    throw new Error(`Invalid PORT: '${raw}'`);
  }
  const num = Number(String(raw).trim());
  if (!Number.isSafeInteger(num) || num < 1 || num > 65535) {
    throw new Error(`PORT out of range (1..65535): '${raw}'`);
  }
  return num;
}

export async function startServer({
  buildPath = process.argv[2] || "./build/server/index.js",
  port = parsePort(process.env.PORT),
  host = process.env.HOST || undefined,
  log = (line) => console.log(line),
} = {}) {
  process.env.NODE_ENV = process.env.NODE_ENV ?? "production";

  const resolvedBuildPath = path.resolve(buildPath);
  const build = await import(url.pathToFileURL(resolvedBuildPath).href);

  const rawAssetsDir =
    typeof build.assetsBuildDirectory === "string" && build.assetsBuildDirectory.trim()
      ? build.assetsBuildDirectory
      : path.join(path.dirname(resolvedBuildPath), "..", "client");
  const assetsBuildDirectory = path.isAbsolute(rawAssetsDir)
    ? rawAssetsDir
    : path.resolve(process.cwd(), rawAssetsDir);
  const publicDirectory = path.resolve(process.cwd(), "public");

  const requestListener = createRequestListener({
    build,
    mode: process.env.NODE_ENV,
  });

  const handler = createConsoleRequestHandler({
    requestListener,
    assetsBuildDirectory,
    publicDirectory,
    log,
  });

  const server = http.createServer((req, res) => {
    void handler(req, res).catch((err) => {
      console.error("[web-console] Unhandled request error:", err);
      if (!res.headersSent) {
        applyDefaultSecurityHeaders("/", res);
        res.writeHead(500, { "Content-Type": "text/plain; charset=utf-8" });
      }
      if (!res.writableEnded) {
        res.end("Internal Server Error");
      }
    });
  });

  await new Promise((resolve, reject) => {
    server.once("error", reject);
    const onListen = () => {
      server.off("error", reject);
      const addr = server.address();
      const boundPort = typeof addr === "object" && addr ? addr.port : port;
      log(`[web-console] Listening on http://${host || "0.0.0.0"}:${boundPort}`);
      resolve(undefined);
    };
    if (host) {
      server.listen(port, host, onListen);
    } else {
      server.listen(port, onListen);
    }
  });

  const shutdown = (signal) => {
    log(`[web-console] Received ${signal}, shutting down gracefully...`);
    server.close((err) => {
      if (err) {
        console.error("[web-console] Shutdown error:", err);
        process.exitCode = 1;
      }
    });
  };
  process.once("SIGTERM", () => shutdown("SIGTERM"));
  process.once("SIGINT", () => shutdown("SIGINT"));

  return server;
}

const isDirectMain =
  Boolean(process.argv[1]) &&
  path.resolve(process.argv[1]) === url.fileURLToPath(import.meta.url);

if (isDirectMain) {
  startServer().catch((err) => {
    console.error("[web-console] Fatal startup error:", err);
    process.exit(1);
  });
}
