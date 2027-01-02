import { RefreshCw } from "lucide-react";
import { isRouteErrorResponse, Link, useRevalidator, useRouteError } from "react-router";

import { Button } from "~/components/ui/button";
import { Card, CardContent, CardFooter, CardHeader } from "~/components/ui/card";

export function ConsoleErrorPanel({
  heading,
  details,
  stack,
  useAnchors = false,
  onRetry,
  retrying = false,
}: {
  heading: string;
  details: string;
  stack?: string;
  useAnchors?: boolean;
  onRetry?: () => void;
  retrying?: boolean;
}) {
  return (
    <Card role="alert" className="mx-auto w-full max-w-[520px]">
      <CardHeader>
        <div className="flex items-center gap-2.5">
          <div
            className="grid size-7 shrink-0 place-items-center rounded-sm bg-primary font-mono text-[13px] font-bold text-primary-foreground"
            aria-hidden="true"
          >
            EF
          </div>
          <div className="flex min-w-0 flex-col">
            <span className="text-[11px] font-medium uppercase tracking-[0.05em] text-muted-foreground">
              Eidos Remote Index Console
            </span>
            <h1 className="m-0 text-base font-semibold leading-snug tracking-[-0.01em] text-foreground">
              {heading}
            </h1>
          </div>
        </div>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        <p className="m-0 text-[13.5px] text-ink-secondary">{details}</p>
        {stack && (
          <pre className="m-0 overflow-x-auto rounded-sm border border-border bg-secondary p-3 font-mono text-xs break-words whitespace-pre-wrap">
            {stack}
          </pre>
        )}
      </CardContent>
      <CardFooter className="flex-wrap justify-start gap-2">
        {onRetry && (
          <Button
            type="button"
            variant="default"
            size="sm"
            disabled={retrying}
            onClick={onRetry}
          >
            <RefreshCw
              data-icon="inline-start"
              aria-hidden="true"
              className={retrying ? "animate-spin" : undefined}
            />
            {retrying ? "Retrying…" : "Retry"}
          </Button>
        )}
        <Button asChild variant={onRetry ? "outline" : "default"} size="sm">
          {useAnchors ? (
            <a href="/">Return to Repositories</a>
          ) : (
            <Link to="/">Return to Repositories</Link>
          )}
        </Button>
        <Button asChild variant="outline" size="sm">
          {useAnchors ? <a href="/jobs">Index Jobs</a> : <Link to="/jobs">Index Jobs</Link>}
        </Button>
      </CardFooter>
    </Card>
  );
}

/**
 * Shared child-route ErrorBoundary rendered inside `ConsoleLayout`'s `<Outlet />` so that
 * upstream 503 / network errors keep the sidebar, offline banner, Refresh, and Logout shell mounted.
 */
export function ConsoleRouteErrorBoundary() {
  const error = useRouteError();
  const revalidator = useRevalidator();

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

  return (
    <div className="py-6" id="console-route-error-boundary">
      <ConsoleErrorPanel
        heading={heading}
        details={details}
        onRetry={() => revalidator.revalidate()}
        retrying={revalidator.state === "loading"}
      />
    </div>
  );
}
