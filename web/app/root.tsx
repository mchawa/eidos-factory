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

const THEME_INIT_SCRIPT = `(function(){try{var s=localStorage.getItem("eidos-console-theme");var m=window.matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light";document.documentElement.dataset.theme=s==="dark"||s==="light"?s:m;}catch(e){}})();`;

export function Layout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" suppressHydrationWarning>
      <head>
        <meta charSet="utf-8" />
        <meta name="viewport" content="width=device-width, initial-scale=1" />
        <Meta />
        <Links />
        <script dangerouslySetInnerHTML={{ __html: THEME_INIT_SCRIPT }} />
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
    <main className="login-page">
      <section className="login-card">
        <div className="brand-header" style={{ padding: 0, border: 0, margin: 0 }}>
          <div className="brand-mark">EF</div>
          <div>
            <div className="brand-title">Eidos Factory Console</div>
            <div className="brand-sub">{heading}</div>
          </div>
        </div>
        <p style={{ margin: 0, color: "var(--ink-secondary)" }}>{details}</p>
        {stack && <pre className="code-block">{stack}</pre>}
        <div style={{ display: "flex", gap: "8px", flexWrap: "wrap" }}>
          <a href="/" className="btn btn-primary">
            Return to Mission Control
          </a>
          <a href="/tickets" className="btn">
            Tickets Queue
          </a>
        </div>
      </section>
    </main>
  );
}
