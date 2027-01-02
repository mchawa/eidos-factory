import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  RefreshCw,
  RotateCcw,
  XCircle,
} from "lucide-react";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import {
  Form,
  useFetcher,
  useRevalidator,
  useSearchParams,
} from "react-router";

import type { Route } from "./+types/jobs";
import { ConfirmActionButton } from "~/components/ConfirmActionButton";
import { ConsoleRouteErrorBoundary } from "~/components/ConsoleErrorPanel";
import { StatusBadge } from "~/components/StatusBadge";
import { Alert, AlertDescription } from "~/components/ui/alert";
import { Badge } from "~/components/ui/badge";
import { Button } from "~/components/ui/button";
import { Card, CardHeader, CardTitle } from "~/components/ui/card";
import { Empty, EmptyDescription } from "~/components/ui/empty";
import { Field, FieldLabel } from "~/components/ui/field";
import { Input } from "~/components/ui/input";
import { NativeSelect } from "~/components/ui/native-select";
import {
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableHeader,
  TableRow,
} from "~/components/ui/table";
import { ApiIndexError, createApiIndexClient, rethrowIfAuthError } from "~/lib/api.server";
import {
  formatJobDuration,
  formatNumber,
  formatRelativeAge,
  shortHash,
} from "~/lib/format";
import { assertSameOriginMutation, requireAdminSession } from "~/lib/session.server";
import type { IndexJobRecord, IndexJobStatus } from "~/lib/types";
import { parseIntStrict } from "~/lib/validation";

export { ConsoleRouteErrorBoundary as ErrorBoundary };

const JOB_STATUSES: readonly IndexJobStatus[] = [
  "queued",
  "running",
  "succeeded",
  "failed",
  "cancelled",
];

const PAGE_SIZE = 50;

export const meta: Route.MetaFunction = ({ loaderData }) => [
  {
    title:
      loaderData && typeof loaderData.total === "number"
        ? `Index Jobs (${loaderData.total}) — Eidos Remote Index Console`
        : "Index Jobs Queue — Eidos Remote Index Console",
  },
  {
    name: "description",
    content:
      "Monitor PostgreSQL index_jobs queue execution, worker leases, error diagnostics, retry, and cancellation.",
  },
];

export async function loader({ request }: Route.LoaderArgs) {
  const session = requireAdminSession(request);
  const url = new URL(request.url);
  const rawStatus = (url.searchParams.get("status") ?? "").trim().toLowerCase();
  const status = JOB_STATUSES.includes(rawStatus as IndexJobStatus)
    ? (rawStatus as IndexJobStatus)
    : "";
  const rawRepoId = (url.searchParams.get("repo_id") ?? "").trim();
  const parsedRepoId = rawRepoId ? parseIntStrict(rawRepoId, { min: 1 }) : null;
  const repoIdError =
    rawRepoId && parsedRepoId === null
      ? "Repository ID must be a positive integer."
      : null;
  const repoId = parsedRepoId ?? undefined;
  const page = Math.max(
    1,
    parseIntStrict(url.searchParams.get("page"), { min: 1, defaultValue: 1 }) ?? 1,
  );
  const offset = (page - 1) * PAGE_SIZE;

  if (repoIdError) {
    return {
      jobs: [] as IndexJobRecord[],
      total: 0,
      page,
      pageSize: PAGE_SIZE,
      filters: { status, repoId: rawRepoId },
      repoIdError,
      serverNowMs: Date.now(),
    };
  }

  const client = createApiIndexClient({
    apiToken: session.token,
    actor: session.actor,
  });

  try {
    const jobsPage = await client.listJobs({
      status: status || undefined,
      repoId,
      limit: PAGE_SIZE,
      offset,
    });

    return {
      jobs: jobsPage.items,
      total: jobsPage.total,
      page,
      pageSize: PAGE_SIZE,
      filters: { status, repoId: rawRepoId },
      repoIdError: null as string | null,
      serverNowMs: Date.now(),
    };
  } catch (err) {
    rethrowIfAuthError(err, request);
    throw err;
  }
}

export interface JobsActionResult {
  ok?: boolean;
  message?: string;
  error?: string;
}

export async function action({ request }: Route.ActionArgs) {
  assertSameOriginMutation(request);
  const session = requireAdminSession(request);
  const formData = await request.formData();
  const intent = String(formData.get("intent") ?? "").trim();
  const jobId = parseIntStrict(formData.get("job_id"), { min: 1 });

  if (jobId === null) {
    return Response.json({ error: "job_id must be a positive integer." }, { status: 400 });
  }

  const client = createApiIndexClient({
    apiToken: session.token,
    actor: session.actor,
  });

  try {
    if (intent === "retry_job") {
      const retried = await client.retryJob(jobId);
      return {
        ok: true,
        message: `Retried job #${jobId} → queued job #${retried.id}.`,
      } satisfies JobsActionResult;
    }

    if (intent === "cancel_job") {
      const cancelled = await client.cancelJob(jobId);
      return {
        ok: true,
        message: `Cancelled job #${cancelled.id}.`,
      } satisfies JobsActionResult;
    }

    return Response.json({ error: `Unsupported action: ${intent}` }, { status: 400 });
  } catch (err) {
    rethrowIfAuthError(err, request);
    const message = err instanceof ApiIndexError ? err.message : "Job operation failed.";
    return Response.json(
      { error: message },
      { status: err instanceof ApiIndexError ? err.status : 500 },
    );
  }
}

function JobRowActions({
  job,
  onFeedback,
}: {
  job: IndexJobRecord;
  onFeedback: (kind: "success" | "danger", text: string) => void;
}) {
  const retryFetcher = useFetcher<JobsActionResult>();
  const cancelFetcher = useFetcher<JobsActionResult>();
  const lastRetryDataRef = useRef<JobsActionResult | undefined>(undefined);
  const lastCancelDataRef = useRef<JobsActionResult | undefined>(undefined);

  useEffect(() => {
    if (
      retryFetcher.state === "idle" &&
      retryFetcher.data &&
      retryFetcher.data !== lastRetryDataRef.current
    ) {
      lastRetryDataRef.current = retryFetcher.data;
      if (retryFetcher.data.error) {
        onFeedback("danger", retryFetcher.data.error);
      } else if (retryFetcher.data.message) {
        onFeedback("success", retryFetcher.data.message);
      }
    }
  }, [retryFetcher.state, retryFetcher.data, onFeedback]);

  useEffect(() => {
    if (
      cancelFetcher.state === "idle" &&
      cancelFetcher.data &&
      cancelFetcher.data !== lastCancelDataRef.current
    ) {
      lastCancelDataRef.current = cancelFetcher.data;
      if (cancelFetcher.data.error) {
        onFeedback("danger", cancelFetcher.data.error);
      } else if (cancelFetcher.data.message) {
        onFeedback("success", cancelFetcher.data.message);
      }
    }
  }, [cancelFetcher.state, cancelFetcher.data, onFeedback]);

  const canRetry = job.status === "failed" || job.status === "cancelled";
  const canCancel = job.status === "queued" || job.status === "running";
  const isBusy = retryFetcher.state !== "idle" || cancelFetcher.state !== "idle";

  return (
    <div className="flex flex-wrap items-center gap-1.5">
      {canRetry && (
        <Button
          id={`retry-job-${job.id}-btn`}
          type="button"
          variant="outline"
          size="sm"
          disabled={isBusy}
          onClick={() => {
            const fd = new FormData();
            fd.set("intent", "retry_job");
            fd.set("job_id", String(job.id));
            retryFetcher.submit(fd, { method: "post", action: "/jobs" });
          }}
        >
          <RotateCcw data-icon="inline-start" aria-hidden="true" />
          Retry
        </Button>
      )}
      {canCancel && (
        <ConfirmActionButton
          id={`cancel-job-${job.id}-btn`}
          triggerLabel="Cancel"
          triggerIcon={<XCircle data-icon="inline-start" aria-hidden="true" />}
          variant="destructive"
          size="sm"
          disabled={isBusy}
          dialogTitle={`Cancel index job #${job.id}?`}
          dialogDescription="Marks the job cancelled. If a worker is currently building this job, its next lease heartbeat will abort cleanly."
          confirmLabel="Cancel Job"
          onConfirm={() => {
            const fd = new FormData();
            fd.set("intent", "cancel_job");
            fd.set("job_id", String(job.id));
            cancelFetcher.submit(fd, { method: "post", action: "/jobs" });
          }}
        />
      )}
      {!canRetry && !canCancel && (
        <span className="mono text-xs text-muted-foreground">—</span>
      )}
    </div>
  );
}

export default function JobsQueuePage({ loaderData }: Route.ComponentProps) {
  const { jobs, total, page, pageSize, filters, repoIdError = null, serverNowMs } = loaderData;
  const revalidator = useRevalidator();
  const [, setSearchParams] = useSearchParams();
  const [banner, setBanner] = useState<{ kind: "success" | "danger"; text: string } | null>(null);
  const jobsHeadingId = useId();

  const handleRowFeedback = useCallback((kind: "success" | "danger", text: string) => {
    setBanner({ kind, text });
  }, []);

  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const isOutOfRangePage = page > totalPages && page > 1;
  const hasFilters = Boolean(filters.status || filters.repoId);

  const setStatusFilter = (nextStatus: string) => {
    const next = new URLSearchParams();
    if (nextStatus) next.set("status", nextStatus);
    if (filters.repoId) next.set("repo_id", filters.repoId);
    setSearchParams(next);
  };

  const goToPage = (nextPage: number) => {
    const next = new URLSearchParams();
    if (filters.status) next.set("status", filters.status);
    if (filters.repoId) next.set("repo_id", filters.repoId);
    if (nextPage > 1) next.set("page", String(nextPage));
    setSearchParams(next);
  };

  return (
    <>
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="m-0 text-[21px] font-semibold tracking-[-0.02em] text-foreground">
            Index Job Queue
          </h1>
          <p className="m-0 mt-1 text-[13px] text-ink-secondary">
            Live PostgreSQL <code className="mono">index_jobs</code> queue with commit coalescing,
            worker lease tracking, retry, and cancellation.
          </p>
        </div>
        <Button
          id="jobs-refresh-btn"
          type="button"
          variant="outline"
          size="sm"
          disabled={revalidator.state === "loading"}
          onClick={() => revalidator.revalidate()}
        >
          <RefreshCw
            data-icon="inline-start"
            className={revalidator.state === "loading" ? "animate-spin" : undefined}
          />
          Refresh Queue
        </Button>
      </div>

      {banner && (
        <Alert
          id="jobs-feedback"
          variant={banner.kind}
          role={banner.kind === "danger" ? "alert" : "status"}
        >
          {banner.kind === "success" ? <CheckCircle2 /> : <AlertTriangle />}
          <AlertDescription>{banner.text}</AlertDescription>
        </Alert>
      )}

      {/* Quick Status Filter Pills */}
      <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="Filter jobs by status">
        <Button
          type="button"
          size="sm"
          aria-pressed={filters.status === ""}
          variant={filters.status === "" ? "default" : "outline"}
          onClick={() => setStatusFilter("")}
        >
          All
        </Button>
        {JOB_STATUSES.map((st) => (
          <Button
            key={st}
            type="button"
            size="sm"
            aria-pressed={filters.status === st}
            variant={filters.status === st ? "default" : "outline"}
            onClick={() => setStatusFilter(st)}
          >
            {st}
          </Button>
        ))}
      </div>

      <Card>
        <CardHeader>
          <CardTitle id={jobsHeadingId}>
            <Activity aria-hidden="true" />
            Indexing Jobs ({formatNumber(total)})
          </CardTitle>
        </CardHeader>

        <div className="border-b border-border px-4 py-2.5">
          <Form
            key={`jobs-filters-${filters.status}-${filters.repoId}`}
            method="get"
            className="flex flex-wrap items-center gap-2"
          >
            <Field className="w-[160px]">
              <FieldLabel htmlFor="jobs-status-select" className="sr-only">
                Status
              </FieldLabel>
              <NativeSelect
                id="jobs-status-select"
                name="status"
                className="h-8 text-xs"
                defaultValue={filters.status}
              >
                <option value="">All Statuses</option>
                {JOB_STATUSES.map((st) => (
                  <option key={st} value={st}>
                    {st}
                  </option>
                ))}
              </NativeSelect>
            </Field>
            <Field className="w-[130px]" data-invalid={repoIdError ? true : undefined}>
              <FieldLabel htmlFor="jobs-repo-filter" className="sr-only">
                Repository ID
              </FieldLabel>
              <Input
                id="jobs-repo-filter"
                name="repo_id"
                type="text"
                inputMode="numeric"
                className="h-8 font-mono text-xs"
                placeholder="Repo #ID…"
                defaultValue={filters.repoId}
                aria-invalid={repoIdError ? true : undefined}
                aria-describedby={repoIdError ? "jobs-repo-id-error" : undefined}
              />
            </Field>
            <Button type="submit" size="sm" variant="default">
              Filter
            </Button>
            {hasFilters && (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => setSearchParams({})}
              >
                Clear
              </Button>
            )}
          </Form>
          {repoIdError && (
            <Alert id="jobs-repo-id-error" variant="danger" role="alert" className="mt-2.5">
              <AlertTriangle aria-hidden="true" />
              <AlertDescription>{repoIdError}</AlertDescription>
            </Alert>
          )}
        </div>

        <TableContainer tabIndex={0} role="region" aria-labelledby={jobsHeadingId}>
          {jobs.length === 0 ? (
            <Empty>
              <EmptyDescription>
                {repoIdError
                  ? "Enter a valid positive integer repository ID or clear the filter."
                  : isOutOfRangePage
                    ? total > 0
                      ? `Page ${page} is out of range (${formatNumber(total)} total across ${totalPages} ${totalPages === 1 ? "page" : "pages"}).`
                      : `Page ${page} is empty.`
                    : hasFilters
                      ? "No index jobs match the current filters."
                      : "No indexing jobs recorded yet. Trigger Rebuild Now on a repository or configure push webhooks."}
              </EmptyDescription>
              {isOutOfRangePage && (
                <div className="mt-3 flex flex-wrap items-center justify-center gap-2">
                  <Button type="button" variant="outline" size="sm" onClick={() => goToPage(1)}>
                    Back to page 1
                  </Button>
                  {totalPages > 1 && (
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      onClick={() => goToPage(totalPages)}
                    >
                      Go to page {totalPages}
                    </Button>
                  )}
                </div>
              )}
            </Empty>
          ) : (
            <Table>
              <TableHeader>
                <TableRow className="hover:bg-transparent">
                  <TableHead>Job</TableHead>
                  <TableHead>Repository &amp; Target</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead>Attempts</TableHead>
                  <TableHead>Worker</TableHead>
                  <TableHead>Duration &amp; Timing</TableHead>
                  <TableHead>Error Details</TableHead>
                  <TableHead>Actions</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {jobs.map((job) => (
                  <TableRow key={job.id}>
                    <TableCell className="mono text-xs font-semibold text-foreground">
                      #{job.id}
                    </TableCell>
                    <TableCell>
                      <div className="flex flex-col gap-0.5">
                        <span className="mono text-xs font-semibold text-foreground">
                          {job.repo_slug ?? `Repo #${job.repo_id}`}
                        </span>
                        <div className="flex flex-wrap items-center gap-1.5 font-mono text-[11px] text-muted-foreground">
                          <span>{job.branch ?? "default"}</span>
                          {job.requested_sha && (
                            <code title={job.requested_sha}>
                              {shortHash(job.requested_sha, 8)}
                            </code>
                          )}
                          <Badge variant="neutral" className="px-1.5 py-0 text-[10px]">
                            {job.trigger_source}
                          </Badge>
                        </div>
                      </div>
                    </TableCell>
                    <TableCell>
                      <StatusBadge value={job.status} />
                    </TableCell>
                    <TableCell className="mono text-xs">
                      {job.attempts} / {job.max_attempts}
                    </TableCell>
                    <TableCell>
                      <div className="flex flex-col gap-0.5 font-mono text-xs">
                        <span className="text-foreground">{job.worker_id ?? "—"}</span>
                        {job.status === "running" && job.lease_expires_at && (
                          <span className="text-[11px] text-muted-foreground">
                            lease {formatRelativeAge(job.lease_expires_at, serverNowMs)}
                          </span>
                        )}
                      </div>
                    </TableCell>
                    <TableCell>
                      <div className="flex flex-col gap-0.5 font-mono text-xs">
                        <span className="text-foreground">
                          {formatJobDuration(job.started_at, job.finished_at, serverNowMs)}
                        </span>
                        <span className="text-[11px] text-muted-foreground">
                          created {formatRelativeAge(job.created_at, serverNowMs)}
                        </span>
                      </div>
                    </TableCell>
                    <TableCell className="max-w-[280px]">
                      {job.error_message ? (
                        <details>
                          <summary className="cursor-pointer truncate rounded-sm text-xs font-medium text-destructive focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring">
                            {job.error_message.slice(0, 64)}
                            {job.error_message.length > 64 ? "…" : ""}
                          </summary>
                          <pre className="m-0 mt-1.5 max-w-[320px] overflow-x-auto rounded-sm border border-border bg-secondary p-2 font-mono text-[11px] break-words whitespace-pre-wrap text-destructive">
                            {job.error_message}
                          </pre>
                        </details>
                      ) : (
                        <span className="mono text-xs text-muted-foreground">—</span>
                      )}
                    </TableCell>
                    <TableCell>
                      <JobRowActions job={job} onFeedback={handleRowFeedback} />
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </TableContainer>

        {(totalPages > 1 || page > 1) && (
          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border px-4 py-2.5 text-xs text-muted-foreground">
            <span className="mono">
              Page {page} of {totalPages} ({formatNumber(total)} total)
            </span>
            <div className="flex items-center gap-1.5">
              {isOutOfRangePage && (
                <Button type="button" variant="outline" size="sm" onClick={() => goToPage(1)}>
                  Back to page 1
                </Button>
              )}
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={page <= 1}
                onClick={() => goToPage(Math.max(1, Math.min(page - 1, totalPages)))}
              >
                Previous
              </Button>
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={page >= totalPages}
                onClick={() => goToPage(page + 1)}
              >
                Next
              </Button>
            </div>
          </div>
        )}
      </Card>
    </>
  );
}
