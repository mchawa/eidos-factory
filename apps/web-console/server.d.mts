import type http from "node:http";

export declare const CONSOLE_SECURITY_HEADERS: Readonly<{
  "X-Frame-Options": "DENY";
  "Content-Security-Policy": "frame-ancestors 'none'";
  "X-Content-Type-Options": "nosniff";
  "Referrer-Policy": "no-referrer";
  "Cache-Control": "no-store";
}>;

export declare function redactPortalLogPath(rawUrl: string): string;
export declare function isPortalPathname(pathname: string): boolean;
export declare function applyDefaultSecurityHeaders(
  pathname: string,
  res: Pick<http.ServerResponse, "setHeader">,
): void;
export declare function createConsoleRequestHandler(options: {
  requestListener: http.RequestListener;
  assetsBuildDirectory?: string | null;
  publicDirectory?: string | null;
  log?: (line: string) => void;
}): (req: http.IncomingMessage, res: http.ServerResponse) => Promise<void>;
export declare function startServer(options?: {
  buildPath?: string;
  port?: number;
  host?: string;
  log?: (line: string) => void;
}): Promise<http.Server>;
