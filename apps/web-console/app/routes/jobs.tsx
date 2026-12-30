import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  RefreshCw,
  RotateCcw,
  XCircle,
} from "lucide-react";
import { useEffect, useId, useState } from "react";
import {
  Form,
  useFetcher,
  useRevalidator,
  useSearchParams,
} from "react-router";

import type { Route } from "./+types/jobs";
import { ConfirmActionButton } from "~/components/ConfirmActionButton";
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
import { requireAdminSession } from "~/lib/session.server";
import type { IndexJobStatus } from "~/lib/types";
import { parseIntStrict } from "~/lib/validation";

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
  const repoId = parseIntStrict(rawRepoId, { min: 1 }) ?? undefined;
  const page = Math.max(
    1,
    parseIntStrict(url.searchParams.get("page"), { min: 1, defaultValue: 1 }) ?? 1,
  );
  const offset = (page - 1) * PAGE_SIZE;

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

export default function JobsQueuePage({ loaderData }: Route.ComponentProps) {
  const { jobs, total, page, pageSize, filters, serverNowMs } = loaderData;
  const revalidator = useRevalidator();
  const [, setSearchParams] = useSearchParams();
  const jobFetcher = useFetcher<JobsActionResult>();
  const [banner, setBanner] = useState<{ kind: "success" | "danger"; text: string } | null>(null);
  const jobsHeadingId = useId();

  useEffect(() => {
    if (jobFetcher.state === "idle" && jobFetcher.data) {
      if (jobFetcher.data.error) {
        setBanner({ kind: "danger", text: jobFetcher.data.error });
      } else if (jobFetcher.data.message) {
        setBanner({ kind: "success", text: jobFetcher.data.message });
      }
    }
  }, [jobFetcher.state, jobFetcher.data]);

  const busyJobId =
    jobFetcher.state !== "idle" ? String(jobFetcher.formData?.get("job_id") ?? "") : "";
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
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
            <Activity />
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
            <Field className="w-[130px]">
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
        </div>

        <TableContainer tabIndex={0} role="region" aria-labelledby={jobsHeadingId}>
          {jobs.length === 0 ? (
            <Empty>
              <EmptyDescription>
                {hasFilters
                  ? "No index jobs match the current filters."
                  : "No indexing jobs recorded yet. Trigger Rebuild Now on a repository or configure push webhooks."}
              </EmptyDescription>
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
                {jobs.map((job) => {
                  const canRetry = job.status === "failed" || job.status === "cancelled";
                  const canCancel = job.status === "queued" || job.status === "running";
                  const isBusy = busyJobId === String(job.id);

                  return (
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
                            <summary className="cursor-pointer truncate text-xs font-medium text-destructive">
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
                                jobFetcher.submit(fd, { method: "post", action: "/jobs" });
                              }}
                            >
                              <RotateCcw data-icon="inline-start" />
                              Retry
                            </Button>
                          )}
                          {canCancel && (
                            <ConfirmActionButton
                              id={`cancel-job-${job.id}-btn`}
                              triggerLabel="Cancel"
                              triggerIcon={<XCircle data-icon="inline-start" />}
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
                                jobFetcher.submit(fd, { method: "post", action: "/jobs" });
                              }}
                            />
                          )}
                          {!canRetry && !canCancel && (
                            <span className="mono text-xs text-muted-foreground">—</span>
                          )}
                        </div>
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          )}
        </TableContainer>

        {totalPages > 1 && (
          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border px-4 py-2.5 text-xs text-muted-foreground">
            <span className="mono">
              Page {page} of {totalPages} ({formatNumber(total)} total)
            </span>
            <div className="flex items-center gap-1.5">
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={page <= 1}
                onClick={() => goToPage(page - 1)}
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
