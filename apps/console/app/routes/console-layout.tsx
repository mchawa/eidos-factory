import { useCallback, useEffect, useRef, useState } from "react";
import { Form, isRouteErrorResponse, Link, NavLink, Outlet, useRevalidator, useRouteError } from "react-router";
import {
  Activity,
  CheckSquare,
  ExternalLink,
  GitMerge,
  ListChecks,
  Lock,
  LogOut,
  Menu,
  Moon,
  Plus,
  ScrollText,
  ShieldAlert,
  Sun,
  X,
} from "lucide-react";

import type { Route } from "./+types/console-layout";
import { SubmitTicketDrawer } from "~/components/SubmitTicketDrawer";
import { ConsoleApiError, createConsoleApiClient } from "~/lib/api.server";
import { requireOperatorSession } from "~/lib/session.server";
import type { OverviewPayload, SanitizedConfigPayload } from "~/lib/types";

export async function loader({ request }: Route.LoaderArgs) {
  const session = await requireOperatorSession(request);
  const client = createConsoleApiClient({ actor: session.actor });

  let overview: OverviewPayload | null = null;
  let config: SanitizedConfigPayload | null = null;
  let backendError: string | null = null;

  try {
    [overview, config] = await Promise.all([client.getOverview(), client.getConfig()]);
  } catch (err) {
    backendError = err instanceof ConsoleApiError ? err.message : "Unable to reach Console Ops API.";
  }

  return {
    actor: session.actor,
    overview,
    config,
    backendError,
    externalLinks: {
      temporalUiUrl: (process.env.TEMPORAL_UI_URL || "").trim() || null,
      eidosPortalUrl: (process.env.EIDOS_PORTAL_URL || "").trim() || null,
    },
  };
}

export default function ConsoleLayout({ loaderData }: Route.ComponentProps) {
  const { actor, overview, config, backendError, externalLinks } = loaderData;
  const revalidator = useRevalidator();
  const revalidatorRef = useRef(revalidator);
  revalidatorRef.current = revalidator;
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [theme, setTheme] = useState<"light" | "dark">("light");
  const [sseState, setSseState] = useState<"connecting" | "live" | "offline">("connecting");

  const openDrawer = useCallback(() => setDrawerOpen(true), []);
  const closeDrawer = useCallback(() => setDrawerOpen(false), []);

  useEffect(() => {
    const current = document.documentElement.dataset.theme;
    setTheme(current === "dark" ? "dark" : "light");
  }, []);

  useEffect(() => {
    let closed = false;
    const source = new EventSource("/api/events");
    source.onopen = () => {
      if (!closed) setSseState("live");
    };
    const triggerRefresh = () => {
      if (!closed && revalidatorRef.current.state === "idle") {
        revalidatorRef.current.revalidate();
      }
    };
    source.addEventListener("overview", () => {
      if (!closed) setSseState("live");
    });
    for (const evt of [
      "ticket_submitted",
      "spec_approved",
      "ticket_cancelled",
      "ticket_retried",
      "locks_released",
      "ticket_flags_updated",
      "circuit_breaker_changed",
      "delta_archive_triggered",
    ]) {
      source.addEventListener(evt, triggerRefresh);
    }
    source.onerror = () => {
      if (!closed) setSseState("offline");
    };
    return () => {
      closed = true;
      source.close();
    };
  }, []);

  const toggleTheme = () => {
    const next = theme === "dark" ? "light" : "dark";
    setTheme(next);
    document.documentElement.dataset.theme = next;
    try {
      localStorage.setItem("eidos-console-theme", next);
    } catch {
      // ignore storage errors
    }
  };

  const pendingApprovals = overview?.awaiting_spec_approval ?? 0;
  const activeLocks = overview?.active_locks ?? 0;
  const activeWaves = overview?.active_waves ?? 0;
  const breakerOpen = overview?.circuit_breaker.state === "open";

  return (
    <div className="console-shell">
      <aside className={`console-sidebar ${sidebarOpen ? "open" : ""}`} aria-label="Primary console navigation">
        <div className="brand-header">
          <div className="brand-mark">EF</div>
          <div style={{ minWidth: 0 }}>
            <div className="brand-title">{overview?.factory_name || config?.name || "eidos-factory"}</div>
            <div className="brand-sub">Operator Console</div>
          </div>
          <button
            type="button"
            className="btn btn-ghost btn-sm mobile-menu-btn"
            style={{ marginLeft: "auto" }}
            onClick={() => setSidebarOpen(false)}
            aria-label="Close sidebar"
          >
            <X size={16} />
          </button>
        </div>

        <div className="nav-section-label">Control Tower</div>
        <ul className="nav-list">
          <li>
            <NavLink to="/" end className={({ isActive }) => `nav-link ${isActive ? "active" : ""}`} onClick={() => setSidebarOpen(false)}>
              <span className="nav-link-left">
                <Activity size={15} />
                Mission Control
              </span>
            </NavLink>
          </li>
          <li>
            <NavLink to="/approvals" className={({ isActive }) => `nav-link ${isActive ? "active" : ""}`} onClick={() => setSidebarOpen(false)}>
              <span className="nav-link-left">
                <CheckSquare size={15} />
                Approval Inbox
              </span>
              {pendingApprovals > 0 && <span className="nav-counter warning">{pendingApprovals}</span>}
            </NavLink>
          </li>
          <li>
            <NavLink to="/tickets" className={({ isActive }) => `nav-link ${isActive ? "active" : ""}`} onClick={() => setSidebarOpen(false)}>
              <span className="nav-link-left">
                <ListChecks size={15} />
                Tickets Queue
              </span>
              {overview && <span className="nav-counter">{overview.total_tickets}</span>}
            </NavLink>
          </li>
        </ul>

        <div className="nav-section-label">Scale & Governance</div>
        <ul className="nav-list">
          <li>
            <NavLink to="/locks" className={({ isActive }) => `nav-link ${isActive ? "active" : ""}`} onClick={() => setSidebarOpen(false)}>
              <span className="nav-link-left">
                <Lock size={15} />
                Conflict Graph
              </span>
              {activeLocks > 0 && <span className="nav-counter">{activeLocks}</span>}
            </NavLink>
          </li>
          <li>
            <NavLink to="/waves" className={({ isActive }) => `nav-link ${isActive ? "active" : ""}`} onClick={() => setSidebarOpen(false)}>
              <span className="nav-link-left">
                <GitMerge size={15} />
                Wave Merge Queue
              </span>
              {activeWaves > 0 && <span className="nav-counter">{activeWaves}</span>}
            </NavLink>
          </li>
          <li>
            <NavLink to="/audit" className={({ isActive }) => `nav-link ${isActive ? "active" : ""}`} onClick={() => setSidebarOpen(false)}>
              <span className="nav-link-left">
                <ScrollText size={15} />
                Audit & Config
              </span>
            </NavLink>
          </li>
        </ul>

        {(externalLinks.temporalUiUrl || externalLinks.eidosPortalUrl) && (
          <>
            <div className="nav-section-label">Companion Surfaces</div>
            <ul className="nav-list">
              {externalLinks.temporalUiUrl && (
                <li>
                  <a href={externalLinks.temporalUiUrl} target="_blank" rel="noreferrer" className="nav-link">
                    <span className="nav-link-left">Temporal UI</span>
                    <ExternalLink size={13} />
                  </a>
                </li>
              )}
              {externalLinks.eidosPortalUrl && (
                <li>
                  <a href={externalLinks.eidosPortalUrl} target="_blank" rel="noreferrer" className="nav-link">
                    <span className="nav-link-left">Eidos Living Portal</span>
                    <ExternalLink size={13} />
                  </a>
                </li>
              )}
            </ul>
          </>
        )}

        <div className="sidebar-footer">
          <div className="operator-chip">
            <span className="operator-handle" title={actor}>
              {actor}
            </span>
            <Form method="post" action="/logout">
              <button id="logout-btn" type="submit" className="btn btn-ghost btn-sm" title="Sign out">
                <LogOut size={13} />
              </button>
            </Form>
          </div>
        </div>
      </aside>

      <div className="console-main">
        <header className="console-topbar">
          <div className="topbar-left">
            <button
              type="button"
              className="btn btn-ghost btn-sm mobile-menu-btn"
              onClick={() => setSidebarOpen(true)}
              aria-label="Open navigation menu"
            >
              <Menu size={18} />
            </button>
            <span className="sse-pill" id="sse-status">
              <span
                className={`status-dot ${sseState === "live" ? "success" : sseState === "connecting" ? "warning" : "danger"}`}
              />
              {sseState === "live" ? "SSE Live" : sseState === "connecting" ? "Connecting" : "Stream Offline"}
            </span>
            {breakerOpen && (
              <span className="badge badge-danger" id="topbar-breaker-alert">
                <ShieldAlert size={12} />
                Circuit Breaker Open
              </span>
            )}
          </div>

          <div className="topbar-right">
            <button
              id="theme-toggle-btn"
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={toggleTheme}
              aria-label="Toggle light or dark theme"
            >
              {theme === "dark" ? <Sun size={15} /> : <Moon size={15} />}
              <span className="hide-mobile">{theme === "dark" ? "Light" : "Dark"}</span>
            </button>
            <button
              id="global-submit-ticket-btn"
              type="button"
              className="btn btn-primary btn-sm"
              onClick={openDrawer}
              disabled={breakerOpen}
              title={breakerOpen ? "Reset circuit breaker to dispatch new tickets" : "Dispatch a new ticket"}
            >
              <Plus size={14} />
              New Ticket
            </button>
          </div>
        </header>

        <main className="console-content">
          {backendError && (
            <div className="banner banner-danger" role="alert">
              <span>
                <strong>Console Ops API Unreachable:</strong> {backendError}
              </span>
            </div>
          )}
          <Outlet context={{ overview, config, openSubmitDrawer: openDrawer }} />
        </main>
      </div>

      {drawerOpen && (
        <SubmitTicketDrawer
          open
          onClose={closeDrawer}
          repos={overview?.repos ?? []}
          config={config}
        />
      )}
    </div>
  );
}

export function ErrorBoundary() {
  const error = useRouteError();
  let heading = "Console View Error";
  let details = "An unexpected error occurred while loading this console screen.";

  if (isRouteErrorResponse(error)) {
    heading = error.status === 404 ? "404 — Resource Not Found" : `HTTP ${error.status}`;
    if (typeof error.data === "string" && error.data.trim()) {
      details = error.data;
    } else if (error.statusText) {
      details = error.statusText;
    }
  } else if (error instanceof Error) {
    details = error.message;
  }

  return (
    <main className="login-page">
      <section className="login-card" role="alert">
        <div className="brand-header" style={{ padding: 0, border: 0, margin: 0 }}>
          <div className="brand-mark">EF</div>
          <div>
            <div className="brand-title">Eidos Factory Console</div>
            <div className="brand-sub">{heading}</div>
          </div>
        </div>
        <p style={{ margin: 0, color: "var(--ink-secondary)" }}>{details}</p>
        <div style={{ display: "flex", gap: "8px", flexWrap: "wrap" }}>
          <Link to="/" className="btn btn-primary">
            Mission Control
          </Link>
          <Link to="/tickets" className="btn">
            Tickets Queue
          </Link>
        </div>
      </section>
    </main>
  );
}
