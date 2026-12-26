import {
  isRouteErrorResponse,
  Links,
  Meta,
  Outlet,
  Scripts,
  ScrollRestoration,
} from "react-router";

import type { Route } from "./+types/root";
import "./app.css";
import { ConsoleErrorPanel } from "~/components/ConsoleErrorPanel";

export const links: Route.LinksFunction = () => [
  { rel: "preconnect", href: "https://fonts.googleapis.com" },
  {
    rel: "preconnect",
    href: "https://fonts.gstatic.com",
    crossOrigin: "anonymous",
  },
  {
    rel: "stylesheet",
    href: "https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500;600&family=IBM+Plex+Sans:wght@400;500;600;700&display=swap",
  },
];

const PREFS_INIT_SCRIPT = `(function(){try{var s=localStorage.getItem("eidos-console-theme");var m=window.matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light";var t=s==="dark"||s==="light"?s:m;document.documentElement.dataset.theme=t;var mc=document.querySelector('meta[name="theme-color"]');if(mc){mc.setAttribute("content",t==="dark"?"#111418":"#f5f4f0");}var d=localStorage.getItem("eidos-console-density");if(d==="compact"||d==="comfortable"){document.documentElement.dataset.density=d;}}catch(e){}})();`;

export function Layout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" suppressHydrationWarning>
      <head>
        <meta charSet="utf-8" />
        <meta name="viewport" content="width=device-width, initial-scale=1" />
        <meta name="theme-color" content="#f5f4f0" />
        <Meta />
        <Links />
        <script dangerouslySetInnerHTML={{ __html: PREFS_INIT_SCRIPT }} />
      </head>
      <body>
        {children}
        <ScrollRestoration />
        <Scripts />
      </body>
    </html>
  );
}

export default function App() {
  return <Outlet />;
}

export function ErrorBoundary({ error }: Route.ErrorBoundaryProps) {
  let heading = "Control-Plane Error";
  let details = "An unexpected error occurred while rendering the console.";
  let stack: string | undefined;

  if (isRouteErrorResponse(error)) {
    heading = error.status === 404 ? "404 — Route Not Found" : `HTTP ${error.status}`;
    if (typeof error.data === "string" && error.data.trim()) {
      details = error.data;
    } else if (error.status === 404) {
      details = "The requested console view does not exist.";
    } else if (error.statusText) {
      details = error.statusText;
    }
  } else if (error instanceof Error) {
    details = error.message;
    if (import.meta.env.DEV) {
      stack = error.stack;
    }
  }

  return (
    <main className="grid min-h-screen place-items-center bg-background p-6">
      <ConsoleErrorPanel heading={heading} details={details} stack={stack} useAnchors />
    </main>
  );
}
