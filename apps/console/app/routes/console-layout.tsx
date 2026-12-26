import {
  Activity,
  Bot,
  CheckSquare,
  Database,
  ExternalLink,
  GitMerge,
  ListChecks,
  Lock,
  LogOut,
  Menu,
  Moon,
  Plus,
  Rows3,
  ScrollText,
  ShieldAlert,
  Sun,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  Form,
  isRouteErrorResponse,
  NavLink,
  Outlet,
  redirect,
  useLocation,
  useNavigation,
  useRevalidator,
  useRouteError,
  type ShouldRevalidateFunctionArgs,
} from "react-router";

import type { Route } from "./+types/console-layout";
import { ConsoleErrorPanel } from "~/components/ConsoleErrorPanel";
import { ConsoleSkeleton } from "~/components/ConsoleSkeleton";
import { SubmitTicketDrawer } from "~/components/SubmitTicketDrawer";
import { Alert, AlertDescription } from "~/components/ui/alert";
import { Badge } from "~/components/ui/badge";
import { Button } from "~/components/ui/button";
import { Separator } from "~/components/ui/separator";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "~/components/ui/sheet";
import { ConsoleApiError, createConsoleApiClient } from "~/lib/api.server";
import { requireOperatorSession } from "~/lib/session.server";
import type {
  AgentProfileRecord,
  DeploymentMode,
  OverviewPayload,
  SanitizedConfigPayload,
} from "~/lib/types";
import { cn } from "~/lib/utils";

export type ConsoleDensity = "comfortable" | "compact";

export interface ConsoleOutletContext {
  overview: OverviewPayload | null;
  config: SanitizedConfigPayload | null;
  agents: AgentProfileRecord[];
  setupCompleted: boolean;
  deploymentMode: DeploymentMode;
  indexServiceConfigured: boolean;
  density: ConsoleDensity;
  openSubmitDrawer: () => void;
}

export const SSE_MUTATION_EVENTS = [
  "ticket_submitted",
  "ticket_created",
  "ticket_updated",
  "spec_approved",
  "ticket_cancelled",
  "ticket_retried",
  "locks_changed",
  "locks_released",
  "pr_merged",
  "pr_closed",
  "ticket_flags_updated",
  "wave_updated",
  "wave_merge_triggered",
  "wave_merge_completed",
  "wave_merge_aborted",
  "circuit_breaker_changed",
  "delta_archive_triggered",
  "settings_updated",
  "repo_updated",
  "remote_index_updated",
  "provider_updated",
  "harness_updated",
  "mcp_updated",
  "agent_updated",
  "allocation_updated",
  "lease_changed",
] as const;

const SSE_DEBOUNCE_MS = 400;

export function shouldRevalidate({
  currentUrl,
  nextUrl,
  formMethod,
  defaultShouldRevalidate,
}: ShouldRevalidateFunctionArgs) {
  // Pure same-route GET filter/search/pagination updates don't alter layout overview/config.
  if (!formMethod && currentUrl.pathname === nextUrl.pathname && currentUrl.search !== nextUrl.search) {
    return false;
  }
  return defaultShouldRevalidate;
}

export async function loader({ request }: Route.LoaderArgs) {
  const session = await requireOperatorSession(request);
  const client = createConsoleApiClient({ actor: session.actor });

  let overview: OverviewPayload | null = null;
  let config: SanitizedConfigPayload | null = null;
  let agents: AgentProfileRecord[] = [];
  let setupCompleted = true;
  let deploymentMode: DeploymentMode = "full";
  let indexServiceConfigured = false;
  let backendError: string | null = null;

  try {
    const setupStatus = await client.getSetupStatus();
    setupCompleted = setupStatus.setup_completed;
    deploymentMode = setupStatus.deployment_mode ?? "full";
    indexServiceConfigured = Boolean(setupStatus.index_service_configured);
    if (!setupCompleted) {
      throw redirect("/setup");
    }
    if (deploymentMode === "index_only") {
      const [ovRes, cfgRes] = await Promise.allSettled([
        client.getOverview(),
        client.getConfig(),
      ]);
      if (ovRes.status === "fulfilled") {
        overview = ovRes.value;
        deploymentMode = ovRes.value.deployment_mode ?? deploymentMode;
        indexServiceConfigured = ovRes.value.index_service_configured ?? indexServiceConfigured;
      }
      if (cfgRes.status === "fulfilled") {
        config = cfgRes.value;
      }
    } else {
      const [ov, cfg, agRes] = await Promise.all([
        client.getOverview(),
        client.getConfig(),
        client.listAgents(),
      ]);
      overview = ov;
      config = cfg;
      agents = agRes.items;
      deploymentMode = ov.deployment_mode ?? deploymentMode;
      indexServiceConfigured = ov.index_service_configured ?? indexServiceConfigured;
    }
  } catch (err) {
    if (err instanceof Response) {
      throw err;
    }
    backendError =
      err instanceof ConsoleApiError ? err.message : "Unable to reach Console Ops API.";
  }

  return {
    actor: session.actor,
    overview,
    config,
    agents,
    setupCompleted,
    deploymentMode,
    indexServiceConfigured,
    backendError,
    externalLinks: {
      temporalUiUrl: (process.env.TEMPORAL_UI_URL || "").trim() || null,
      eidosPortalUrl: (process.env.EIDOS_PORTAL_URL || "").trim() || null,
    },
  };
}

function SidebarNavContent({
  actor,
  overview,
  config,
  deploymentMode,
  externalLinks,
  onNavigate,
}: {
  actor: string;
  overview: OverviewPayload | null;
  config: SanitizedConfigPayload | null;
  deploymentMode: DeploymentMode;
  externalLinks: { temporalUiUrl: string | null; eidosPortalUrl: string | null };
  onNavigate?: () => void;
}) {
  const isIndexOnly = deploymentMode === "index_only";
  const pendingApprovals = overview?.awaiting_spec_approval ?? 0;
  const activeLocks = overview?.active_locks ?? 0;
  const activeWaves = overview?.active_waves ?? 0;
  const repoCount = overview?.repos?.length ?? 0;

  const linkClass = ({ isActive }: { isActive: boolean }) =>
    cn(
      "flex min-h-8 items-center justify-between gap-2 rounded-sm px-2.5 py-1.5 text-[13.5px] font-medium no-underline transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring",
      isActive
        ? "bg-primary-tint font-semibold text-primary"
        : "text-ink-secondary hover:bg-accent hover:text-foreground",
    );

  return (
    <div className="flex h-full flex-col gap-1 overflow-y-auto overscroll-contain px-3 py-3.5">
      <div className="mb-2 flex flex-col gap-1.5 border-b border-border px-2 pb-3.5 pt-1">
        <div className="flex items-center gap-2.5">
          <div
            className="grid size-7 shrink-0 place-items-center rounded-sm bg-primary font-mono text-[13px] font-bold text-primary-foreground"
            aria-hidden="true"
          >
            EF
          </div>
          <div className="min-w-0">
            <div className="truncate text-[13.5px] font-semibold leading-tight tracking-[-0.01em] text-foreground">
              {overview?.factory_name || config?.name || "eidos-factory"}
            </div>
            <div className="font-mono text-[11px] text-muted-foreground">Operator Console</div>
          </div>
        </div>
        {isIndexOnly && (
          <Badge variant="info" className="w-fit" data-testid="sidebar-mode-badge">
            <Database />
            Remote Index Only
          </Badge>
        )}
      </div>

      <nav aria-label="Primary console navigation" className="flex flex-col gap-1">
        {isIndexOnly ? (
          <>
            <div className="px-2 pb-1 pt-2 text-[10.5px] font-semibold uppercase tracking-[0.08em] text-muted-foreground">
              Remote Index
            </div>
            <ul className="m-0 flex list-none flex-col gap-0.5 p-0">
              <li>
                <NavLink to="/index" className={linkClass} onClick={onNavigate}>
                  <span className="flex min-w-0 items-center gap-2">
                    <Database className="size-[15px] shrink-0" aria-hidden="true" />
                    <span className="truncate">Remote Index</span>
                  </span>
                  {repoCount > 0 && (
                    <Badge variant="neutral" className="px-1.5 py-0">
                      {repoCount}
                    </Badge>
                  )}
                </NavLink>
              </li>
              <li>
                <NavLink to="/audit" className={linkClass} onClick={onNavigate}>
                  <span className="flex min-w-0 items-center gap-2">
                    <ScrollText className="size-[15px] shrink-0" aria-hidden="true" />
                    <span className="truncate">Audit &amp; Settings</span>
                  </span>
                </NavLink>
              </li>
            </ul>
          </>
        ) : (
          <>
            <div className="px-2 pb-1 pt-2 text-[10.5px] font-semibold uppercase tracking-[0.08em] text-muted-foreground">
              Control Tower
            </div>
            <ul className="m-0 flex list-none flex-col gap-0.5 p-0">
              <li>
                <NavLink to="/" end className={linkClass} onClick={onNavigate}>
                  <span className="flex min-w-0 items-center gap-2">
                    <Activity className="size-[15px] shrink-0" aria-hidden="true" />
                    <span className="truncate">Mission Control</span>
                  </span>
                </NavLink>
              </li>
              <li>
                <NavLink to="/approvals" className={linkClass} onClick={onNavigate}>
                  <span className="flex min-w-0 items-center gap-2">
                    <CheckSquare className="size-[15px] shrink-0" aria-hidden="true" />
                    <span className="truncate">Approval Inbox</span>
                  </span>
                  {pendingApprovals > 0 && (
                    <Badge variant="warning" className="px-1.5 py-0">
                      {pendingApprovals}
                    </Badge>
                  )}
                </NavLink>
              </li>
              <li>
                <NavLink to="/tickets" className={linkClass} onClick={onNavigate}>
                  <span className="flex min-w-0 items-center gap-2">
                    <ListChecks className="size-[15px] shrink-0" aria-hidden="true" />
                    <span className="truncate">Tickets Queue</span>
                  </span>
                  {overview && (
                    <Badge variant="neutral" className="px-1.5 py-0">
                      {overview.total_tickets}
                    </Badge>
                  )}
                </NavLink>
              </li>
            </ul>

            <div className="px-2 pb-1 pt-3 text-[10.5px] font-semibold uppercase tracking-[0.08em] text-muted-foreground">
              Scale &amp; Governance
            </div>
            <ul className="m-0 flex list-none flex-col gap-0.5 p-0">
              <li>
                <NavLink to="/index" className={linkClass} onClick={onNavigate}>
                  <span className="flex min-w-0 items-center gap-2">
                    <Database className="size-[15px] shrink-0" aria-hidden="true" />
                    <span className="truncate">Remote Index</span>
                  </span>
                  {repoCount > 0 && (
                    <Badge variant="neutral" className="px-1.5 py-0">
                      {repoCount}
                    </Badge>
                  )}
                </NavLink>
              </li>
              <li>
                <NavLink to="/locks" className={linkClass} onClick={onNavigate}>
                  <span className="flex min-w-0 items-center gap-2">
                    <Lock className="size-[15px] shrink-0" aria-hidden="true" />
                    <span className="truncate">Conflict Graph</span>
                  </span>
                  {activeLocks > 0 && (
                    <Badge variant="neutral" className="px-1.5 py-0">
                      {activeLocks}
                    </Badge>
                  )}
                </NavLink>
              </li>
              <li>
                <NavLink to="/waves" className={linkClass} onClick={onNavigate}>
                  <span className="flex min-w-0 items-center gap-2">
                    <GitMerge className="size-[15px] shrink-0" aria-hidden="true" />
                    <span className="truncate">Wave Merge Queue</span>
                  </span>
                  {activeWaves > 0 && (
                    <Badge variant="neutral" className="px-1.5 py-0">
                      {activeWaves}
                    </Badge>
                  )}
                </NavLink>
              </li>
              <li>
                <NavLink to="/agents" className={linkClass} onClick={onNavigate}>
                  <span className="flex min-w-0 items-center gap-2">
                    <Bot className="size-[15px] shrink-0" aria-hidden="true" />
                    <span className="truncate">Agents &amp; Runtime</span>
                  </span>
                </NavLink>
              </li>
              <li>
                <NavLink to="/audit" className={linkClass} onClick={onNavigate}>
                  <span className="flex min-w-0 items-center gap-2">
                    <ScrollText className="size-[15px] shrink-0" aria-hidden="true" />
                    <span className="truncate">Audit &amp; Config</span>
                  </span>
                </NavLink>
              </li>
            </ul>
          </>
        )}

        {((!isIndexOnly && externalLinks.temporalUiUrl) || externalLinks.eidosPortalUrl) && (
          <>
            <div className="px-2 pb-1 pt-3 text-[10.5px] font-semibold uppercase tracking-[0.08em] text-muted-foreground">
              Companion Surfaces
            </div>
            <ul className="m-0 flex list-none flex-col gap-0.5 p-0">
              {!isIndexOnly && externalLinks.temporalUiUrl && (
                <li>
                  <a
                    href={externalLinks.temporalUiUrl}
                    target="_blank"
                    rel="noreferrer"
                    className="flex min-h-8 items-center justify-between gap-2 rounded-sm px-2.5 py-1.5 text-[13.5px] font-medium text-ink-secondary no-underline transition-colors hover:bg-accent hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
                  >
                    <span className="truncate">Temporal UI</span>
                    <ExternalLink className="size-3.5 shrink-0" aria-hidden="true" />
                  </a>
                </li>
              )}
              {externalLinks.eidosPortalUrl && (
                <li>
                  <a
                    href={externalLinks.eidosPortalUrl}
                    target="_blank"
                    rel="noreferrer"
                    className="flex min-h-8 items-center justify-between gap-2 rounded-sm px-2.5 py-1.5 text-[13.5px] font-medium text-ink-secondary no-underline transition-colors hover:bg-accent hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
                  >
                    <span className="truncate">Eidos Living Portal</span>
                    <ExternalLink className="size-3.5 shrink-0" aria-hidden="true" />
                  </a>
                </li>
              )}
            </ul>
          </>
        )}
      </nav>

      <div className="mt-auto flex flex-col gap-2 pt-3">
        <Separator />
        <div className="flex items-center justify-between gap-2 rounded-sm bg-secondary px-2 py-1.5 text-xs">
          <span className="mono min-w-0 truncate font-medium text-foreground" title={actor}>
            {actor}
          </span>
          <Form method="post" action="/logout">
            <Button
              id="logout-btn"
              type="submit"
              variant="ghost"
              size="icon-sm"
              aria-label="Sign out"
              title="Sign out"
            >
              <LogOut />
            </Button>
          </Form>
        </div>
      </div>
    </div>
  );
}

export default function ConsoleLayout({ loaderData }: Route.ComponentProps) {
  const {
    actor,
    overview,
    config,
    agents,
    setupCompleted,
    deploymentMode,
    indexServiceConfigured,
    backendError,
    externalLinks,
  } = loaderData;
  const revalidator = useRevalidator();
  const navigation = useNavigation();
  const location = useLocation();
  const revalidatorRef = useRef(revalidator);
  const pendingSseRefreshRef = useRef(false);

  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [theme, setTheme] = useState<"light" | "dark">("light");
  const [density, setDensity] = useState<ConsoleDensity>("comfortable");
  const [sseState, setSseState] = useState<"connecting" | "live" | "offline">("connecting");

  const effectiveMode: DeploymentMode = overview?.deployment_mode ?? deploymentMode ?? "full";
  const isIndexOnly = effectiveMode === "index_only";

  const openDrawer = useCallback(() => setDrawerOpen(true), []);
  const closeDrawer = useCallback(() => setDrawerOpen(false), []);

  useEffect(() => {
    revalidatorRef.current = revalidator;
    if (revalidator.state === "idle" && pendingSseRefreshRef.current) {
      pendingSseRefreshRef.current = false;
      revalidator.revalidate();
    }
  }, [revalidator]);

  useEffect(() => {
    setTheme(document.documentElement.dataset.theme === "dark" ? "dark" : "light");
    setDensity(document.documentElement.dataset.density === "compact" ? "compact" : "comfortable");
  }, []);

  useEffect(() => {
    let closed = false;
    let debounceTimer: ReturnType<typeof setTimeout> | null = null;
    let pendingWhileHidden = false;

    const flushRefresh = () => {
      debounceTimer = null;
      if (closed) return;
      if (document.hidden) {
        pendingWhileHidden = true;
        return;
      }
      if (revalidatorRef.current.state === "idle") {
        revalidatorRef.current.revalidate();
      } else {
        pendingSseRefreshRef.current = true;
      }
    };

    const scheduleRefresh = () => {
      if (closed) return;
      if (debounceTimer !== null) return;
      debounceTimer = setTimeout(flushRefresh, SSE_DEBOUNCE_MS);
    };

    const handleVisibility = () => {
      if (!document.hidden && pendingWhileHidden) {
        pendingWhileHidden = false;
        scheduleRefresh();
      }
    };

    const source = new EventSource("/api/events");
    source.onopen = () => {
      if (!closed) setSseState("live");
    };
    source.addEventListener("overview", () => {
      if (!closed) setSseState("live");
    });
    for (const evt of SSE_MUTATION_EVENTS) {
      source.addEventListener(evt, scheduleRefresh);
    }
    source.onerror = () => {
      if (!closed) setSseState("offline");
    };
    document.addEventListener("visibilitychange", handleVisibility);

    return () => {
      closed = true;
      if (debounceTimer !== null) clearTimeout(debounceTimer);
      document.removeEventListener("visibilitychange", handleVisibility);
      source.close();
    };
  }, []);

  const toggleTheme = () => {
    const next = theme === "dark" ? "light" : "dark";
    setTheme(next);
    document.documentElement.dataset.theme = next;
    const metaTheme = document.querySelector('meta[name="theme-color"]');
    if (metaTheme) {
      metaTheme.setAttribute("content", next === "dark" ? "#111418" : "#f5f4f0");
    }
    try {
      localStorage.setItem("eidos-console-theme", next);
    } catch {
      // ignore storage errors
    }
  };

  const toggleDensity = () => {
    const next: ConsoleDensity = density === "compact" ? "comfortable" : "compact";
    setDensity(next);
    document.documentElement.dataset.density = next;
    try {
      localStorage.setItem("eidos-console-density", next);
    } catch {
      // ignore storage errors
    }
  };

  const breakerOpen = !isIndexOnly && overview?.circuit_breaker.state === "open";
  const indexDisabled = Boolean(!isIndexOnly && config && !config.integrations.index_enabled);
  const showHomeSkeleton =
    navigation.state === "loading" &&
    location.pathname !== "/" &&
    navigation.location?.pathname === "/";

  return (
    <div className="grid min-h-screen grid-cols-1 min-[821px]:grid-cols-[var(--sidebar-width)_minmax(0,1fr)]">
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:fixed focus:left-3 focus:top-3 focus:z-[60] focus:rounded-sm focus:bg-primary focus:px-3 focus:py-2 focus:text-xs focus:font-semibold focus:text-primary-foreground focus:outline-2 focus:outline-offset-2 focus:outline-ring"
      >
        Skip to main content
      </a>

      {/* Desktop persistent sidebar */}
      <aside className="sticky top-0 hidden h-dvh border-r border-border bg-sidebar min-[821px]:block">
        <SidebarNavContent
          actor={actor}
          overview={overview}
          config={config}
          deploymentMode={effectiveMode}
          externalLinks={externalLinks}
        />
      </aside>

      {/* Mobile navigation Sheet (focus-trapped, Escape close, backdrop, scroll lock) */}
      <Sheet open={mobileMenuOpen} onOpenChange={setMobileMenuOpen}>
        <SheetContent side="left" closeLabel="Close navigation menu">
          <SheetTitle className="sr-only">Console Navigation</SheetTitle>
          <SheetDescription className="sr-only">
            Navigate between Eidos Factory Operator Console views.
          </SheetDescription>
          <SidebarNavContent
            actor={actor}
            overview={overview}
            config={config}
            deploymentMode={effectiveMode}
            externalLinks={externalLinks}
            onNavigate={() => setMobileMenuOpen(false)}
          />
        </SheetContent>
      </Sheet>

      <div className="flex min-w-0 flex-col">
        <header className="sticky top-0 z-20 flex h-[var(--topbar-height)] items-center justify-between gap-3 border-b border-border bg-card px-3.5 min-[821px]:px-6">
          <div className="flex min-w-0 items-center gap-2.5">
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              className="min-[821px]:hidden"
              onClick={() => setMobileMenuOpen(true)}
              aria-label="Open navigation menu"
            >
              <Menu />
            </Button>
            <span
              id="sse-status"
              className="mono inline-flex items-center gap-1.5 rounded-sm border border-border bg-secondary px-2 py-0.5 text-[11px] text-ink-secondary"
            >
              <span
                aria-hidden="true"
                className={cn(
                  "size-[7px] shrink-0 rounded-full",
                  sseState === "live"
                    ? "bg-success"
                    : sseState === "connecting"
                      ? "bg-warning"
                      : "bg-destructive",
                )}
              />
              {sseState === "live"
                ? "SSE Live"
                : sseState === "connecting"
                  ? "Connecting…"
                  : "Stream Offline"}
            </span>
            {breakerOpen && (
              <Badge variant="danger" id="topbar-breaker-alert">
                <ShieldAlert />
                Circuit Breaker Open
              </Badge>
            )}
          </div>

          <div className="flex min-w-0 items-center gap-2">
            <Button
              id="density-toggle-btn"
              type="button"
              variant="ghost"
              size="sm"
              onClick={toggleDensity}
              aria-pressed={density === "compact"}
              aria-label={`Switch to ${density === "compact" ? "comfortable" : "compact"} density`}
              title={`Density: ${density}`}
            >
              <Rows3 data-icon="inline-start" />
              <span className="hidden sm:inline">
                {density === "compact" ? "Compact" : "Comfortable"}
              </span>
            </Button>
            <Button
              id="theme-toggle-btn"
              type="button"
              variant="ghost"
              size="sm"
              onClick={toggleTheme}
              aria-label={`Switch to ${theme === "dark" ? "light" : "dark"} theme`}
            >
              {theme === "dark" ? (
                <Sun data-icon="inline-start" />
              ) : (
                <Moon data-icon="inline-start" />
              )}
              <span className="hidden sm:inline">{theme === "dark" ? "Light" : "Dark"}</span>
            </Button>
            {!isIndexOnly && (
              <Button
                id="global-submit-ticket-btn"
                type="button"
                variant="default"
                size="sm"
                onClick={openDrawer}
                disabled={breakerOpen}
                title={
                  breakerOpen
                    ? "Reset circuit breaker to dispatch new tickets"
                    : "Dispatch a new ticket"
                }
              >
                <Plus data-icon="inline-start" />
                New Ticket
              </Button>
            )}
          </div>
        </header>

        <main
          id="main-content"
          tabIndex={-1}
          className="mx-auto flex w-full max-w-[1480px] flex-col gap-[18px] px-[var(--content-pad-x)] pb-10 pt-[var(--content-pad-y)] outline-none"
        >
          {backendError && (
            <Alert variant="danger" role="alert">
              <AlertDescription>
                <strong>Console Ops API Unreachable:</strong> {backendError}
              </AlertDescription>
            </Alert>
          )}
          {!backendError && indexDisabled && (
            <Alert variant="warning" role="status">
              <AlertDescription>
                <strong>Index Service Offline:</strong> Blast-radius collision previews are
                unavailable until <code className="mono">index_service</code> is connected.
              </AlertDescription>
            </Alert>
          )}
          {showHomeSkeleton ? (
            <ConsoleSkeleton />
          ) : (
            <Outlet
              context={
                {
                  overview,
                  config,
                  agents,
                  setupCompleted,
                  deploymentMode: effectiveMode,
                  indexServiceConfigured,
                  density,
                  openSubmitDrawer: openDrawer,
                } satisfies ConsoleOutletContext
              }
            />
          )}
        </main>
      </div>

      {!isIndexOnly && drawerOpen && (
        <SubmitTicketDrawer
          onClose={closeDrawer}
          repos={overview?.repos ?? []}
          config={config}
          agents={agents}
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
    <main className="grid min-h-screen place-items-center bg-background p-6">
      <ConsoleErrorPanel heading={heading} details={details} />
    </main>
  );
}
