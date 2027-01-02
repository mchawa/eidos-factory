import {
  Activity,
  Database,
  KeyRound,
  LogOut,
  Menu,
  Moon,
  RefreshCw,
  Rows3,
  Settings,
  Sun,
} from "lucide-react";
import { useEffect, useState } from "react";
import {
  Form,
  isRouteErrorResponse,
  NavLink,
  Outlet,
  useLocation,
  useNavigation,
  useRevalidator,
  useRouteError,
  useRouteLoaderData,
  type ShouldRevalidateFunctionArgs,
} from "react-router";

import type { Route } from "./+types/console-layout";
import { ConsoleErrorPanel } from "~/components/ConsoleErrorPanel";
import { ConsoleSkeleton } from "~/components/ConsoleSkeleton";
import { Alert, AlertDescription } from "~/components/ui/alert";
import { Badge } from "~/components/ui/badge";
import { Button } from "~/components/ui/button";
import { Separator } from "~/components/ui/separator";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "~/components/ui/sheet";
import { ApiIndexError, createApiIndexClient, rethrowIfAuthError } from "~/lib/api.server";
import { requireAdminSession, toPublicSessionInfo } from "~/lib/session.server";
import type { AdminOverviewPayload } from "~/lib/types";
import { cn } from "~/lib/utils";

export type ConsoleDensity = "comfortable" | "compact";

export interface ConsoleOutletContext {
  actor: string;
  overview: AdminOverviewPayload | null;
  backendError: string | null;
  density: ConsoleDensity;
}

export function shouldRevalidate({
  currentUrl,
  nextUrl,
  formMethod,
  defaultShouldRevalidate,
}: ShouldRevalidateFunctionArgs) {
  // Pure same-route GET filter/search/pagination updates don't alter layout overview telemetry.
  if (
    !formMethod &&
    currentUrl.pathname === nextUrl.pathname &&
    currentUrl.search !== nextUrl.search
  ) {
    return false;
  }
  return defaultShouldRevalidate;
}

export async function loader({ request }: Route.LoaderArgs) {
  const session = requireAdminSession(request);
  const publicSession = toPublicSessionInfo(session);
  const client = createApiIndexClient({
    apiToken: session.token,
    actor: session.actor,
  });

  let overview: AdminOverviewPayload | null = null;
  let backendError: string | null = null;

  try {
    overview = await client.getOverview();
  } catch (err) {
    rethrowIfAuthError(err, request);
    backendError =
      err instanceof ApiIndexError ? err.message : "Unable to reach API Index server.";
  }

  return {
    actor: publicSession.actor,
    expiresAt: publicSession.expiresAt,
    overview,
    backendError,
  };
}

function SidebarNavContent({
  actor,
  overview,
  logoutButtonId = "logout-btn",
  onNavigate,
}: {
  actor: string;
  overview: AdminOverviewPayload | null;
  logoutButtonId?: string;
  onNavigate?: () => void;
}) {
  const repoCount = overview?.repos_total ?? 0;
  const activeJobs = (overview?.jobs_queued ?? 0) + (overview?.jobs_running ?? 0);
  const failedJobs = overview?.jobs_failed ?? 0;
  const activeTokens = overview?.tokens_active ?? 0;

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
              eidos-factory
            </div>
            <div className="font-mono text-[11px] text-muted-foreground">Remote Index Server</div>
          </div>
        </div>
      </div>

      <nav aria-label="Primary console navigation" className="flex flex-col gap-1">
        <div className="px-2 pb-1 pt-2 text-[10.5px] font-semibold uppercase tracking-[0.08em] text-muted-foreground">
          Operations
        </div>
        <ul className="m-0 flex list-none flex-col gap-0.5 p-0">
          <li>
            <NavLink to="/" end className={linkClass} onClick={onNavigate}>
              <span className="flex min-w-0 items-center gap-2">
                <Database className="size-[15px] shrink-0" aria-hidden="true" />
                <span className="truncate">Repositories</span>
              </span>
              {repoCount > 0 && (
                <Badge variant="neutral" className="px-1.5 py-0">
                  {repoCount}
                </Badge>
              )}
            </NavLink>
          </li>
          <li>
            <NavLink to="/jobs" className={linkClass} onClick={onNavigate}>
              <span className="flex min-w-0 items-center gap-2">
                <Activity className="size-[15px] shrink-0" aria-hidden="true" />
                <span className="truncate">Index Jobs</span>
              </span>
              {failedJobs > 0 ? (
                <Badge variant="danger" className="px-1.5 py-0">
                  {failedJobs} err
                </Badge>
              ) : activeJobs > 0 ? (
                <Badge variant="info" className="px-1.5 py-0">
                  {activeJobs}
                </Badge>
              ) : null}
            </NavLink>
          </li>
          <li>
            <NavLink to="/tokens" className={linkClass} onClick={onNavigate}>
              <span className="flex min-w-0 items-center gap-2">
                <KeyRound className="size-[15px] shrink-0" aria-hidden="true" />
                <span className="truncate">API Tokens</span>
              </span>
              {activeTokens > 0 && (
                <Badge variant="neutral" className="px-1.5 py-0">
                  {activeTokens}
                </Badge>
              )}
            </NavLink>
          </li>
          <li>
            <NavLink to="/settings" className={linkClass} onClick={onNavigate}>
              <span className="flex min-w-0 items-center gap-2">
                <Settings className="size-[15px] shrink-0" aria-hidden="true" />
                <span className="truncate">Settings &amp; Audit</span>
              </span>
            </NavLink>
          </li>
        </ul>
      </nav>

      <div className="mt-auto flex flex-col gap-2 pt-3">
        <Separator />
        <div className="flex items-center justify-between gap-2 rounded-sm bg-secondary px-2 py-1.5 text-xs">
          <span className="mono min-w-0 truncate font-medium text-foreground" title={actor}>
            {actor}
          </span>
          <Form method="post" action="/logout">
            <Button
              id={logoutButtonId}
              type="submit"
              variant="ghost"
              size="icon-sm"
              aria-label="Sign out"
              title="Sign out"
            >
              <LogOut aria-hidden="true" />
            </Button>
          </Form>
        </div>
      </div>
    </div>
  );
}

export default function ConsoleLayout({ loaderData }: Route.ComponentProps) {
  const { actor, overview, backendError } = loaderData;
  const revalidator = useRevalidator();
  const navigation = useNavigation();
  const location = useLocation();

  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const [theme, setTheme] = useState<"light" | "dark">("light");
  const [density, setDensity] = useState<ConsoleDensity>("comfortable");

  useEffect(() => {
    setTheme(document.documentElement.dataset.theme === "dark" ? "dark" : "light");
    setDensity(document.documentElement.dataset.density === "compact" ? "compact" : "comfortable");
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

  const storageHealthy = overview?.storage?.healthy ?? false;
  const embedReady = overview?.embed_service?.ready ?? false;
  const embedEnabled = overview?.embed_service?.enabled ?? false;
  const isRefreshing = revalidator.state === "loading";
  const showSkeleton =
    navigation.state === "loading" &&
    navigation.location?.pathname !== location.pathname;

  return (
    <div className="grid min-h-screen grid-cols-1 min-[821px]:grid-cols-[var(--sidebar-width)_minmax(0,1fr)]">
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:fixed focus:left-3 focus:top-3 focus:z-[60] focus:rounded-sm focus:bg-primary focus:px-3 focus:py-2 focus:text-xs focus:font-semibold focus:text-primary-foreground focus:outline-2 focus:outline-offset-2 focus:outline-ring"
      >
        Skip to main content
      </a>

      {/* Desktop persistent sidebar */}
      <aside
        aria-label="Console sidebar"
        className="sticky top-0 hidden h-dvh border-r border-border bg-sidebar min-[821px]:block"
      >
        <SidebarNavContent actor={actor} overview={overview} logoutButtonId="logout-btn" />
      </aside>

      {/* Mobile navigation Sheet */}
      <Sheet open={mobileMenuOpen} onOpenChange={setMobileMenuOpen}>
        <SheetContent side="left" closeLabel="Close navigation menu">
          <SheetTitle className="sr-only">Console Navigation</SheetTitle>
          <SheetDescription className="sr-only">
            Navigate between Eidos Remote Index Console screens.
          </SheetDescription>
          <SidebarNavContent
            actor={actor}
            overview={overview}
            logoutButtonId="mobile-logout-btn"
            onNavigate={() => setMobileMenuOpen(false)}
          />
        </SheetContent>
      </Sheet>

      <div className="flex min-w-0 flex-col">
        <header className="sticky top-0 z-20 flex h-[var(--topbar-height)] items-center justify-between gap-3 border-b border-border bg-card px-3.5 min-[821px]:px-6">
          <div className="flex min-w-0 items-center gap-2">
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              className="min-[821px]:hidden"
              onClick={() => setMobileMenuOpen(true)}
              aria-label="Open navigation menu"
            >
              <Menu aria-hidden="true" />
            </Button>
            <span
              id="api-index-status"
              className="mono inline-flex items-center gap-1.5 rounded-sm border border-border bg-secondary px-2 py-0.5 text-[11px] text-ink-secondary"
            >
              <span
                aria-hidden="true"
                className={cn(
                  "size-[7px] shrink-0 rounded-full",
                  backendError ? "bg-destructive" : storageHealthy ? "bg-success" : "bg-warning",
                )}
              />
              {backendError
                ? "API Offline"
                : storageHealthy
                  ? "API & Storage Ready"
                  : "Storage Degraded"}
            </span>
            {overview && embedEnabled && (
              <Badge variant={embedReady ? "info" : "warning"} className="hidden sm:inline-flex">
                {embedReady ? "Embeddings Ready" : "Embeddings Warming"}
              </Badge>
            )}
          </div>

          <div className="flex min-w-0 items-center gap-1.5">
            <Button
              id="refresh-telemetry-btn"
              type="button"
              variant="ghost"
              size="sm"
              disabled={isRefreshing}
              onClick={() => revalidator.revalidate()}
              aria-label="Refresh telemetry"
            >
              <RefreshCw
                data-icon="inline-start"
                aria-hidden="true"
                className={isRefreshing ? "animate-spin" : undefined}
              />
              <span className="hidden sm:inline">Refresh</span>
            </Button>
            <Button
              id="density-toggle-btn"
              type="button"
              variant="ghost"
              size="sm"
              onClick={toggleDensity}
              aria-pressed={density === "compact"}
              aria-label="Compact density"
              title={`Compact density: ${density === "compact" ? "on" : "off"}`}
            >
              <Rows3 data-icon="inline-start" aria-hidden="true" />
              <span className="hidden sm:inline">Compact</span>
            </Button>
            <Button
              id="theme-toggle-btn"
              type="button"
              variant="ghost"
              size="sm"
              onClick={toggleTheme}
              aria-pressed={theme === "dark"}
              aria-label="Dark mode"
              title={`Dark mode: ${theme === "dark" ? "on" : "off"}`}
            >
              {theme === "dark" ? (
                <Sun data-icon="inline-start" aria-hidden="true" />
              ) : (
                <Moon data-icon="inline-start" aria-hidden="true" />
              )}
              <span className="hidden sm:inline">Dark</span>
            </Button>
          </div>
        </header>

        <main
          id="main-content"
          tabIndex={-1}
          className="mx-auto flex w-full max-w-[1480px] flex-col gap-[18px] px-[var(--content-pad-x)] pb-10 pt-[var(--content-pad-y)] outline-none"
        >
          {backendError && (
            <Alert variant="danger" role="alert" id="layout-backend-error">
              <AlertDescription>
                <strong>API Index Server Unreachable:</strong> {backendError}
              </AlertDescription>
            </Alert>
          )}
          {showSkeleton ? (
            <ConsoleSkeleton />
          ) : (
            <Outlet
              context={
                {
                  actor,
                  overview,
                  backendError,
                  density,
                } satisfies ConsoleOutletContext
              }
            />
          )}
        </main>
      </div>
    </div>
  );
}

export function ErrorBoundary() {
  const error = useRouteError();
  const revalidator = useRevalidator();
  const layoutData = useRouteLoaderData("routes/console-layout") as
    | {
        actor?: string;
        overview?: AdminOverviewPayload | null;
        backendError?: string | null;
      }
    | undefined;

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
    const maybeStatus = (error as { status?: unknown }).status;
    if (typeof maybeStatus === "number" && maybeStatus >= 400) {
      heading = maybeStatus === 503 ? "API Index Unavailable (HTTP 503)" : `HTTP ${maybeStatus}`;
    }
    if (error.message.trim()) {
      details = error.message;
    }
  }

  const actor = layoutData?.actor ?? "console-operator";
  const overview = layoutData?.overview ?? null;
  const backendError = layoutData?.backendError ?? details;
  const isRefreshing = revalidator.state === "loading";

  return (
    <div className="grid min-h-screen grid-cols-1 min-[821px]:grid-cols-[var(--sidebar-width)_minmax(0,1fr)]">
      <aside
        aria-label="Console sidebar"
        className="sticky top-0 hidden h-dvh border-r border-border bg-sidebar min-[821px]:block"
      >
        <SidebarNavContent actor={actor} overview={overview} logoutButtonId="logout-btn" />
      </aside>
      <div className="flex min-w-0 flex-col">
        <header className="sticky top-0 z-20 flex h-[var(--topbar-height)] items-center justify-between gap-3 border-b border-border bg-card px-3.5 min-[821px]:px-6">
          <span
            id="api-index-status"
            className="mono inline-flex items-center gap-1.5 rounded-sm border border-border bg-secondary px-2 py-0.5 text-[11px] text-ink-secondary"
          >
            <span aria-hidden="true" className="size-[7px] shrink-0 rounded-full bg-destructive" />
            API Offline
          </span>
          <div className="flex items-center gap-1.5">
            <Button
              id="refresh-telemetry-btn"
              type="button"
              variant="ghost"
              size="sm"
              disabled={isRefreshing}
              onClick={() => revalidator.revalidate()}
              aria-label="Refresh telemetry"
            >
              <RefreshCw
                data-icon="inline-start"
                aria-hidden="true"
                className={isRefreshing ? "animate-spin" : undefined}
              />
              <span className="hidden sm:inline">Refresh</span>
            </Button>
            <Form method="post" action="/logout" className="min-[821px]:hidden">
              <Button
                id="mobile-logout-btn"
                type="submit"
                variant="ghost"
                size="sm"
                aria-label="Sign out"
              >
                <LogOut data-icon="inline-start" aria-hidden="true" />
                Sign Out
              </Button>
            </Form>
          </div>
        </header>
        <main
          id="main-content"
          tabIndex={-1}
          className="mx-auto flex w-full max-w-[1480px] flex-col gap-[18px] px-[var(--content-pad-x)] pb-10 pt-[var(--content-pad-y)] outline-none"
        >
          <Alert variant="danger" role="alert" id="layout-backend-error">
            <AlertDescription>
              <strong>API Index Server Unreachable:</strong> {backendError}
            </AlertDescription>
          </Alert>
          <ConsoleErrorPanel
            heading={heading}
            details={details}
            onRetry={() => revalidator.revalidate()}
            retrying={isRefreshing}
          />
        </main>
      </div>
    </div>
  );
}
