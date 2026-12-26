import {
  Activity,
  Archive,
  ArrowRight,
  CheckCircle2,
  Cpu,
  Gauge,
  ShieldAlert,
  ShieldCheck,
} from "lucide-react";
import { useEffect, useState } from "react";
import { Link, redirect, useFetcher, useOutletContext, useSearchParams } from "react-router";

import type { ConsoleOutletContext } from "./console-layout";
import type { Route } from "./+types/mission-control";
import { ConfirmActionButton } from "~/components/ConfirmActionButton";
import { StatusBadge } from "~/components/StatusBadge";
import { Alert, AlertDescription } from "~/components/ui/alert";
import { Badge } from "~/components/ui/badge";
import { Button } from "~/components/ui/button";
import {
  Card,
  CardAction,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "~/components/ui/card";
import { Empty, EmptyDescription } from "~/components/ui/empty";
import { Field, FieldLabel } from "~/components/ui/field";
import { Input } from "~/components/ui/input";
import { Separator } from "~/components/ui/separator";
import {
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableHeader,
  TableRow,
} from "~/components/ui/table";
import { ConsoleApiError, createConsoleApiClient } from "~/lib/api.server";
import {
  formatCompactTokens,
  formatDuration,
  formatPercent,
  formatRelativeAge,
  humanizeState,
} from "~/lib/format";
import { requireOperatorSession } from "~/lib/session.server";
import { cn } from "~/lib/utils";
import { parseIntStrict } from "~/lib/validation";

export const meta: Route.MetaFunction = () => [
  { title: "Mission Control — Eidos Factory Console" },
  {
    name: "description",
    content: "Live pipeline flow, concurrency ramp ladder, provider semaphores, and circuit breaker controls.",
  },
];

export async function loader({ request }: Route.LoaderArgs) {
  const session = await requireOperatorSession(request);
  const client = createConsoleApiClient({ actor: session.actor });
  const setupStatus = await client.getSetupStatus();
  if (!setupStatus.setup_completed) {
    throw redirect("/setup");
  }
  if (setupStatus.deployment_mode === "index_only") {
    throw redirect("/index");
  }

  const url = new URL(request.url);
  const rawConcurrency = parseIntStrict(url.searchParams.get("concurrency"), {
    min: 5,
    max: 1000,
    defaultValue: 5,
  });
  const currentConcurrency =
    rawConcurrency !== null && [5, 25, 100, 500, 1000].includes(rawConcurrency)
      ? rawConcurrency
      : 5;
  const minSamples =
    parseIntStrict(url.searchParams.get("min_samples"), {
      min: 1,
      max: 10_000,
      defaultValue: 20,
    }) ?? 20;

  const [readiness, recentAudit] = await Promise.all([
    client.getReadiness({ currentConcurrency, minSamples }),
    client.listAuditEvents({ limit: 8 }),
  ]);

  return {
    readiness,
    recentAudit: recentAudit.items,
    currentConcurrency,
    minSamples,
    serverNowMs: Date.now(),
  };
}

export async function action({ request }: Route.ActionArgs) {
  const session = await requireOperatorSession(request);
  const formData = await request.formData();
  const intent = String(formData.get("intent") || "");
  const client = createConsoleApiClient({ actor: session.actor });

  try {
    if (intent === "trip_breaker") {
      const reason = String(formData.get("reason") || "Manual operator trip").trim();
      await client.tripCircuitBreaker(reason);
      return { ok: true, message: "Wave circuit breaker opened — new dispatches paused." };
    }
    if (intent === "reset_breaker") {
      const reason = String(formData.get("reason") || "Manual operator reset").trim();
      await client.resetCircuitBreaker(reason);
      return { ok: true, message: "Wave circuit breaker reset to closed." };
    }
    if (intent === "trigger_archive") {
      const repoId = parseIntStrict(formData.get("repo_id"), {
        min: 1,
        max: 1_000_000,
        defaultValue: 1,
      });
      const keepRecent = parseIntStrict(formData.get("keep_recent"), {
        min: 1,
        max: 500,
        defaultValue: 15,
      });
      if (repoId === null) {
        return Response.json({ error: "repo_id must be a positive integer." }, { status: 400 });
      }
      if (keepRecent === null) {
        return Response.json(
          { error: "keep_recent must be an integer between 1 and 500." },
          { status: 400 },
        );
      }
      const receipt = await client.triggerDeltaArchive({
        repo_id: repoId,
        keep_recent: keepRecent,
      });
      return { ok: true, message: `DeltaArchiveWorkflow started (${receipt.workflow_id}).` };
    }
    return Response.json({ error: `Unsupported action: ${intent}` }, { status: 400 });
  } catch (err) {
    const message = err instanceof ConsoleApiError ? err.message : "Action failed.";
    return Response.json(
      { error: message },
      { status: err instanceof ConsoleApiError ? err.status : 500 },
    );
  }
}

export default function MissionControlPage({ loaderData }: Route.ComponentProps) {
  const { readiness, recentAudit, currentConcurrency, serverNowMs } = loaderData;
  const { overview } = useOutletContext<ConsoleOutletContext>();
  const breakerFetcher = useFetcher<{ ok?: boolean; message?: string; error?: string }>();
  const archiveFetcher = useFetcher<{ ok?: boolean; message?: string; error?: string }>();
  const [, setSearchParams] = useSearchParams();
  const [breakerReason, setBreakerReason] = useState("");
  const [tripDialogOpen, setTripDialogOpen] = useState(false);
  const [feedback, setFeedback] = useState<{ ok: boolean; text: string } | null>(null);

  useEffect(() => {
    if (breakerFetcher.state === "idle" && breakerFetcher.data) {
      if (breakerFetcher.data.message) setFeedback({ ok: true, text: breakerFetcher.data.message });
      else if (breakerFetcher.data.error) setFeedback({ ok: false, text: breakerFetcher.data.error });
    }
  }, [breakerFetcher.state, breakerFetcher.data]);

  useEffect(() => {
    if (archiveFetcher.state === "idle" && archiveFetcher.data) {
      if (archiveFetcher.data.message) setFeedback({ ok: true, text: archiveFetcher.data.message });
      else if (archiveFetcher.data.error) setFeedback({ ok: false, text: archiveFetcher.data.error });
    }
  }, [archiveFetcher.state, archiveFetcher.data]);

  if (!overview) {
    return (
      <Alert variant="danger" role="alert">
        <AlertDescription>
          Overview telemetry is temporarily unavailable. Check Console Ops API connectivity and
          refresh.
        </AlertDescription>
      </Alert>
    );
  }

  const decision = readiness.decision;
  const metrics = decision.metrics;
  const breaker = overview.circuit_breaker;
  const breakerBusy = breakerFetcher.state !== "idle";
  const archiveBusy = archiveFetcher.state !== "idle";

  const selectRung = (rung: number) => {
    setSearchParams((prev) => {
      const next = new URLSearchParams(prev);
      next.set("concurrency", String(rung));
      return next;
    });
  };

  return (
    <>
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="m-0 text-[21px] font-semibold tracking-[-0.02em] text-foreground">
            Mission Control
          </h1>
          <p className="m-0 mt-1 text-[13px] text-ink-secondary">
            Control-plane telemetry, Option 1 pipeline funnel, and Phase 4 concurrency ramp (
            {overview.factory_name}).
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button asChild size="sm">
            <Link to="/approvals">
              Approval Inbox ({overview.awaiting_spec_approval})
              <ArrowRight data-icon="inline-end" />
            </Link>
          </Button>
          <Button asChild size="sm">
            <Link to="/locks">Conflict Graph ({overview.active_locks})</Link>
          </Button>
        </div>
      </div>

      {breaker.state === "open" && (
        <Alert variant="danger" role="alert">
          <ShieldAlert />
          <AlertDescription>
            <strong>Wave Circuit Breaker Open:</strong> New ticket dispatches are paused
            {breaker.reason ? ` (${breaker.reason})` : ""}. Reset the breaker once upstream health
            recovers.
          </AlertDescription>
        </Alert>
      )}

      {feedback && (
        <Alert
          variant={feedback.ok ? "success" : "danger"}
          role={feedback.ok ? "status" : "alert"}
          id="mission-control-feedback"
        >
          {feedback.ok && <CheckCircle2 />}
          <AlertDescription>{feedback.text}</AlertDescription>
        </Alert>
      )}

      {/* Top KPI Row */}
      <section
        className="grid grid-cols-[repeat(auto-fit,minmax(170px,1fr))] gap-3"
        aria-label="Core factory telemetry"
      >
        <Card>
          <CardContent className="flex min-w-0 flex-col gap-1 px-4 py-3.5">
            <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
              Active Pipeline
            </span>
            <span className="mono text-2xl font-semibold leading-tight tracking-[-0.02em] text-foreground">
              {overview.active_tickets}
            </span>
            <span className="text-xs text-ink-secondary">
              of <span className="mono">{overview.total_tickets}</span> total ·{" "}
              <span className="mono">{overview.merged_tickets}</span> merged
            </span>
          </CardContent>
        </Card>

        <Card>
          <CardContent className="flex min-w-0 flex-col gap-1 px-4 py-3.5">
            <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
              Awaiting Spec Approval
            </span>
            <span
              className={cn(
                "mono text-2xl font-semibold leading-tight tracking-[-0.02em]",
                overview.awaiting_spec_approval > 0 ? "text-warning" : "text-foreground",
              )}
            >
              {overview.awaiting_spec_approval}
            </span>
            <span className="text-xs text-ink-secondary">
              <Link to="/approvals" className="hover:underline">
                Review Draft DLT-* PRs
              </Link>
            </span>
          </CardContent>
        </Card>

        <Card>
          <CardContent className="flex min-w-0 flex-col gap-1 px-4 py-3.5">
            <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
              Active Delta Locks
            </span>
            <span className="mono text-2xl font-semibold leading-tight tracking-[-0.02em] text-foreground">
              {overview.active_locks}
            </span>
            <span className="text-xs text-ink-secondary">
              <span className="mono">{overview.held_locks}</span> held ·{" "}
              <span className="mono">{overview.waiting_locks}</span> waiting
            </span>
          </CardContent>
        </Card>

        <Card>
          <CardContent className="flex min-w-0 flex-col gap-1 px-4 py-3.5">
            <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
              Merge Success Rate
            </span>
            <span className="mono text-2xl font-semibold leading-tight tracking-[-0.02em] text-foreground">
              {formatPercent(metrics.merge_success_rate)}
            </span>
            <span className="text-xs text-ink-secondary">
              target ≥ {formatPercent(readiness.thresholds.min_merge_success_rate, 0)} ·{" "}
              <span className="mono">{metrics.total_tickets}</span> samples
            </span>
          </CardContent>
        </Card>

        <Card>
          <CardContent className="flex min-w-0 flex-col gap-1 px-4 py-3.5">
            <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
              Wave Circuit Breaker
            </span>
            <div className="mt-1">
              <StatusBadge value={breaker.state} />
            </div>
            <span className="text-xs text-ink-secondary">
              rolling failure <span className="mono">{formatPercent(breaker.failure_rate)}</span>
            </span>
          </CardContent>
        </Card>
      </section>

      {/* 14-State Pipeline Funnel */}
      <Card>
        <CardHeader>
          <CardTitle id="funnel-heading">
            <Activity />
            14-State Ticket Pipeline Funnel
          </CardTitle>
          <CardDescription>Click any state to filter /tickets</CardDescription>
        </CardHeader>
        <CardContent>
          <div className="grid grid-cols-[repeat(auto-fit,minmax(115px,1fr))] gap-1.5">
            {overview.funnel.map((item) => (
              <Link
                key={item.state}
                to={`/tickets?state=${item.state}`}
                className="flex flex-col gap-0.5 rounded-sm border border-border bg-secondary px-2.5 py-2 text-foreground no-underline transition-colors hover:border-primary hover:bg-accent focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
              >
                <span className="mono text-lg font-semibold leading-tight">{item.count}</span>
                <span
                  className="text-[11px] capitalize leading-snug text-ink-secondary"
                  title={humanizeState(item.state)}
                >
                  {humanizeState(item.state)}
                </span>
              </Link>
            ))}
          </div>
        </CardContent>
      </Card>

      {/* Ramp Ladder + Readiness Metrics & Controls */}
      <div className="grid grid-cols-1 items-start gap-4 min-[1025px]:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)]">
        <Card>
          <CardHeader>
            <CardTitle id="ramp-heading">
              <Gauge />
              Phase 4 Concurrency Ramp Gate
            </CardTitle>
            <CardAction>
              <StatusBadge value={decision.action} label={`recommendation: ${decision.action}`} />
            </CardAction>
          </CardHeader>
          <CardContent className="flex flex-col gap-4">
            <div className="grid grid-cols-5 gap-2" role="group" aria-label="Concurrency ramp ladder">
              {readiness.ladder.map((rung) => {
                const isCurrent = rung === currentConcurrency;
                const isRec = rung === decision.recommended_concurrency;
                return (
                  <button
                    key={rung}
                    type="button"
                    id={`ramp-rung-${rung}`}
                    aria-pressed={isCurrent}
                    className={cn(
                      "flex cursor-pointer flex-col gap-0.5 rounded-sm border px-3 py-2.5 text-left transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring",
                      isCurrent
                        ? "border-primary bg-primary-tint"
                        : isRec
                          ? "border-success bg-secondary hover:bg-accent"
                          : "border-border bg-secondary hover:bg-accent",
                    )}
                    onClick={() => selectRung(rung)}
                  >
                    <span className="mono text-[17px] font-bold text-foreground">{rung}</span>
                    <span className="text-[11px] text-muted-foreground">
                      {isCurrent ? "Current rung" : isRec ? "Recommended" : "parallel"}
                    </span>
                  </button>
                );
              })}
            </div>

            <div className="grid grid-cols-[repeat(auto-fit,minmax(155px,1fr))] gap-3">
              <div className="flex flex-col gap-1 rounded-md border border-border bg-secondary px-3.5 py-3">
                <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
                  p50 / p95 Wave Latency
                </span>
                <span className="mono text-[17px] font-semibold text-foreground">
                  {formatDuration(metrics.p50_wave_latency_seconds)} /{" "}
                  {formatDuration(metrics.p95_wave_latency_seconds)}
                </span>
                <span className="text-xs text-ink-secondary">gate pass → merged</span>
              </div>
              <div className="flex flex-col gap-1 rounded-md border border-border bg-secondary px-3.5 py-3">
                <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
                  Missed Conflict Rate
                </span>
                <span className="mono text-[17px] font-semibold text-foreground">
                  {formatPercent(metrics.missed_conflict_rate)}
                </span>
                <span className="text-xs text-ink-secondary">
                  max ≤ {formatPercent(readiness.thresholds.max_missed_conflict_rate, 0)}
                </span>
              </div>
              <div className="flex flex-col gap-1 rounded-md border border-border bg-secondary px-3.5 py-3">
                <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
                  Revert / Holdout Fail
                </span>
                <span className="mono text-[17px] font-semibold text-foreground">
                  {formatPercent(metrics.revert_rate)} /{" "}
                  {formatPercent(metrics.holdout_failure_rate)}
                </span>
                <span className="text-xs text-ink-secondary">
                  max revert ≤ {formatPercent(readiness.thresholds.max_revert_rate, 0)}
                </span>
              </div>
              <div className="flex flex-col gap-1 rounded-md border border-border bg-secondary px-3.5 py-3">
                <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
                  Cost / Merged PR
                </span>
                <span className="mono text-[17px] font-semibold text-foreground">
                  {formatCompactTokens(metrics.tokens_per_merged_pr)} tok
                </span>
                <span className="text-xs text-ink-secondary">
                  {formatDuration(metrics.compute_seconds_per_merged_pr)} compute
                </span>
              </div>
            </div>

            <div className="flex flex-col gap-1.5">
              <div className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
                Gate Decision Evidence
              </div>
              <div className="flex flex-wrap gap-1.5">
                {decision.reasons.map((reason) => (
                  <Badge key={reason} variant="neutral">
                    {reason}
                  </Badge>
                ))}
              </div>
            </div>
          </CardContent>
        </Card>

        <div className="flex flex-col gap-4">
          <Card>
            <CardHeader>
              <CardTitle id="providers-heading">
                <Cpu />
                Per-Provider Concurrency Semaphores
              </CardTitle>
              <CardDescription>Temporal task queues</CardDescription>
            </CardHeader>
            <CardContent className="flex flex-col gap-3">
              {overview.providers.map((p) => {
                const pct = Math.round(p.utilization * 100);
                const fillClass =
                  pct >= 85 ? "bg-destructive" : pct >= 60 ? "bg-warning" : "bg-primary";
                return (
                  <div key={p.provider} className="flex flex-col gap-1.5">
                    <div className="flex items-center justify-between text-[13px]">
                      <strong className="mono">{p.provider}</strong>
                      <span className="mono text-ink-secondary">
                        {p.active_runs} / {p.max_concurrent_runs} ({pct}%)
                      </span>
                    </div>
                    <div
                      className="h-[7px] w-full overflow-hidden rounded-full bg-secondary"
                      role="progressbar"
                      aria-label={`${p.provider} semaphore utilization`}
                      aria-valuenow={pct}
                      aria-valuemin={0}
                      aria-valuemax={100}
                    >
                      <div
                        className={cn("h-full rounded-full transition-[width]", fillClass)}
                        style={{
                          width: `${Math.min(100, Math.max(pct, p.active_runs > 0 ? 4 : 0))}%`,
                        }}
                      />
                    </div>
                  </div>
                );
              })}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle id="breaker-controls-heading">
                {breaker.state === "open" ? <ShieldAlert /> : <ShieldCheck />}
                Circuit Breaker &amp; Maintenance
              </CardTitle>
              <StatusBadge value={breaker.state} />
            </CardHeader>
            <CardContent className="flex flex-col gap-3">
              {breaker.reason && (
                <div className="text-[12.5px] text-ink-secondary">
                  Last reason: <span className="mono">{breaker.reason}</span>
                  {breaker.updated_by ? ` (by ${breaker.updated_by})` : ""}
                </div>
              )}

              <breakerFetcher.Form
                method="post"
                className="flex flex-wrap items-center gap-2"
                onSubmit={(e) => {
                  if (breaker.state !== "open") {
                    e.preventDefault();
                    setTripDialogOpen(true);
                  }
                }}
              >
                <Field className="min-w-[180px] flex-1">
                  <FieldLabel htmlFor="breaker-reason-input" className="sr-only">
                    Circuit breaker reason
                  </FieldLabel>
                  <Input
                    id="breaker-reason-input"
                    name="reason"
                    type="text"
                    className="h-8 text-[13px]"
                    autoComplete="off"
                    placeholder={
                      breaker.state === "open"
                        ? "Reset reason (e.g. provider healthy)…"
                        : "Trip reason (e.g. 429 storm)…"
                    }
                    value={breakerReason}
                    onChange={(e) => setBreakerReason(e.target.value)}
                  />
                </Field>
                {breaker.state === "open" ? (
                  <Button
                    id="reset-breaker-btn"
                    type="submit"
                    name="intent"
                    value="reset_breaker"
                    variant="success"
                    size="sm"
                    disabled={breakerBusy}
                  >
                    {breakerBusy ? "Resetting…" : "Reset Breaker"}
                  </Button>
                ) : (
                  <ConfirmActionButton
                    id="trip-breaker-btn"
                    open={tripDialogOpen}
                    onOpenChange={setTripDialogOpen}
                    triggerLabel={breakerBusy ? "Tripping…" : "Trip Breaker (Pause Dispatch)"}
                    variant="destructive"
                    size="sm"
                    disabled={breakerBusy}
                    dialogTitle="Pause all new ticket dispatches?"
                    dialogDescription="Opening the Wave Circuit Breaker halts new workflow dispatches until an operator explicitly resets it."
                    confirmLabel="Trip Circuit Breaker"
                    onConfirm={() => {
                      breakerFetcher.submit(
                        {
                          intent: "trip_breaker",
                          reason: breakerReason.trim() || "Manual operator trip",
                        },
                        { method: "post" },
                      );
                    }}
                  />
                )}
              </breakerFetcher.Form>

              <Separator />

              <archiveFetcher.Form
                method="post"
                className="flex flex-wrap items-center gap-2"
              >
                <input type="hidden" name="intent" value="trigger_archive" />
                <input type="hidden" name="repo_id" value={String(overview.repos[0]?.id ?? 1)} />
                <Field orientation="horizontal">
                  <FieldLabel htmlFor="archive-keep-recent">Keep recent deltas:</FieldLabel>
                  <Input
                    id="archive-keep-recent"
                    name="keep_recent"
                    type="number"
                    className="h-8 w-[84px] font-mono text-xs"
                    defaultValue={15}
                    min={1}
                    max={500}
                  />
                </Field>
                <Button id="trigger-archive-btn" type="submit" size="sm" disabled={archiveBusy}>
                  <Archive data-icon="inline-start" />
                  {archiveBusy ? "Starting…" : "Run Archive"}
                </Button>
              </archiveFetcher.Form>
            </CardContent>
          </Card>
        </div>
      </div>

      {/* Recent Audit Activity */}
      <Card>
        <CardHeader>
          <CardTitle id="recent-audit-heading">Recent Control-Plane Audit Events</CardTitle>
          <Button asChild variant="ghost" size="sm">
            <Link to="/audit">
              View Full Audit Stream
              <ArrowRight data-icon="inline-end" />
            </Link>
          </Button>
        </CardHeader>
        <TableContainer>
          {recentAudit.length === 0 ? (
            <Empty>
              <EmptyDescription>No operational audit events recorded yet.</EmptyDescription>
            </Empty>
          ) : (
            <Table>
              <TableHeader>
                <TableRow className="hover:bg-transparent">
                  <TableHead>Event</TableHead>
                  <TableHead>Actor</TableHead>
                  <TableHead>Ticket</TableHead>
                  <TableHead>When</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {recentAudit.map((ev, idx) => (
                  <TableRow key={ev.id ?? `${ev.event_type}-${idx}`}>
                    <TableCell className="mono">{ev.event_type}</TableCell>
                    <TableCell className="mono">{ev.actor}</TableCell>
                    <TableCell className="mono">
                      {ev.ticket_id ? (
                        <Link to={`/tickets/${ev.ticket_id}`} className="hover:underline">
                          #{ev.ticket_id}
                        </Link>
                      ) : (
                        "system"
                      )}
                    </TableCell>
                    <TableCell className="mono text-muted-foreground">
                      {formatRelativeAge(ev.created_at, serverNowMs)}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </TableContainer>
      </Card>
    </>
  );
}
