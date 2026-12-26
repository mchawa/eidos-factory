import { Form, Link, useActionData, useNavigation, useSearchParams } from "react-router";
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

import type { Route } from "./+types/mission-control";
import { StatusBadge } from "~/components/StatusBadge";
import { ConsoleApiError, createConsoleApiClient } from "~/lib/api.server";
import {
  formatCompactTokens,
  formatDuration,
  formatPercent,
  formatRelativeAge,
  humanizeState,
} from "~/lib/format";
import { requireOperatorSession } from "~/lib/session.server";

export const meta: Route.MetaFunction = () => [
  { title: "Mission Control — Eidos Factory Console" },
  { name: "description", content: "Live pipeline flow, concurrency ramp ladder, provider semaphores, and circuit breaker controls." },
];

export async function loader({ request }: Route.LoaderArgs) {
  const session = await requireOperatorSession(request);
  const url = new URL(request.url);
  const rawConcurrency = Number(url.searchParams.get("concurrency") || "5");
  const currentConcurrency = [5, 25, 100, 500, 1000].includes(rawConcurrency) ? rawConcurrency : 5;
  const minSamples = Math.max(1, Number(url.searchParams.get("min_samples") || "20") || 20);

  const client = createConsoleApiClient({ actor: session.actor });
  const [overview, readiness, recentAudit] = await Promise.all([
    client.getOverview(),
    client.getReadiness({ currentConcurrency, minSamples }),
    client.listAuditEvents({ limit: 8 }),
  ]);

  return {
    overview,
    readiness,
    recentAudit: recentAudit.items,
    currentConcurrency,
    minSamples,
    serverNowMs: Date.now(),
  };
}

function parseIntField(raw: FormDataEntryValue | null, fallback: number): number {
  if (raw === null) return fallback;
  const trimmed = String(raw).trim();
  if (!trimmed) return fallback;
  const parsed = Number(trimmed);
  return Number.isInteger(parsed) ? parsed : fallback;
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
      const repoId = parseIntField(formData.get("repo_id"), 1);
      const keepRecent = parseIntField(formData.get("keep_recent"), 15);
      const receipt = await client.triggerDeltaArchive({ repo_id: repoId, keep_recent: keepRecent });
      return { ok: true, message: `DeltaArchiveWorkflow started (${receipt.workflow_id}).` };
    }
    return Response.json({ error: `Unsupported action: ${intent}` }, { status: 400 });
  } catch (err) {
    const message = err instanceof ConsoleApiError ? err.message : "Action failed.";
    return Response.json({ error: message }, { status: err instanceof ConsoleApiError ? err.status : 500 });
  }
}

export default function MissionControlPage({ loaderData }: Route.ComponentProps) {
  const { overview, readiness, recentAudit, currentConcurrency, serverNowMs } = loaderData;
  const actionData = useActionData<{ ok?: boolean; message?: string; error?: string }>();
  const navigation = useNavigation();
  const [, setSearchParams] = useSearchParams();
  const busy = navigation.state !== "idle";

  const decision = readiness.decision;
  const metrics = decision.metrics;
  const breaker = overview.circuit_breaker;

  const selectRung = (rung: number) => {
    setSearchParams((prev) => {
      const next = new URLSearchParams(prev);
      next.set("concurrency", String(rung));
      return next;
    });
  };

  return (
    <>
      <div className="page-header">
        <div>
          <h1 className="page-title">Mission Control</h1>
          <p className="page-subtitle">
            Control-plane telemetry, Option 1 pipeline funnel, and Phase 4 concurrency ramp ({overview.factory_name}).
          </p>
        </div>
        <div className="header-actions">
          <Link to="/approvals" className="btn btn-sm">
            Approval Inbox ({overview.awaiting_spec_approval})
            <ArrowRight size={13} />
          </Link>
          <Link to="/locks" className="btn btn-sm">
            Conflict Graph ({overview.active_locks})
          </Link>
        </div>
      </div>

      {actionData?.message && (
        <div className="banner banner-success" role="status" id="mission-control-feedback">
          <span style={{ display: "flex", alignItems: "center", gap: "6px" }}>
            <CheckCircle2 size={15} />
            {actionData.message}
          </span>
        </div>
      )}
      {actionData?.error && (
        <div className="banner banner-danger" role="alert">
          <span>{actionData.error}</span>
        </div>
      )}

      {/* Top KPI Row */}
      <section className="kpi-grid" aria-label="Core factory telemetry">
        <div className="kpi-card">
          <span className="kpi-label">Active Pipeline</span>
          <span className="kpi-value">{overview.active_tickets}</span>
          <span className="kpi-footnote">
            of <span className="mono">{overview.total_tickets}</span> total ·{" "}
            <span className="mono">{overview.merged_tickets}</span> merged
          </span>
        </div>
        <div className="kpi-card">
          <span className="kpi-label">Awaiting Spec Approval</span>
          <span className="kpi-value" style={{ color: overview.awaiting_spec_approval > 0 ? "var(--tone-warning)" : undefined }}>
            {overview.awaiting_spec_approval}
          </span>
          <span className="kpi-footnote">
            <Link to="/approvals">Review Draft DLT-* PRs →</Link>
          </span>
        </div>
        <div className="kpi-card">
          <span className="kpi-label">Active Delta Locks</span>
          <span className="kpi-value">{overview.active_locks}</span>
          <span className="kpi-footnote">
            <span className="mono">{overview.held_locks}</span> held ·{" "}
            <span className="mono">{overview.waiting_locks}</span> waiting
          </span>
        </div>
        <div className="kpi-card">
          <span className="kpi-label">Merge Success Rate</span>
          <span className="kpi-value">{formatPercent(metrics.merge_success_rate)}</span>
          <span className="kpi-footnote">
            target ≥ {formatPercent(readiness.thresholds.min_merge_success_rate, 0)} ·{" "}
            <span className="mono">{metrics.total_tickets}</span> samples
          </span>
        </div>
        <div className="kpi-card">
          <span className="kpi-label">Wave Circuit Breaker</span>
          <div style={{ marginTop: "4px" }}>
            <StatusBadge value={breaker.state} />
          </div>
          <span className="kpi-footnote">
            rolling failure <span className="mono">{formatPercent(breaker.failure_rate)}</span>
          </span>
        </div>
      </section>

      {/* 14-State Pipeline Funnel */}
      <section className="panel" aria-labelledby="funnel-heading">
        <div className="panel-header">
          <h2 id="funnel-heading" className="panel-title">
            <Activity size={15} />
            14-State Ticket Pipeline Funnel
          </h2>
          <span className="panel-meta">Click any state to filter /tickets</span>
        </div>
        <div className="panel-body">
          <div className="funnel-strip">
            {overview.funnel.map((item) => (
              <Link key={item.state} to={`/tickets?state=${item.state}`} className="funnel-cell">
                <span className="funnel-count">{item.count}</span>
                <span className="funnel-name" title={humanizeState(item.state)}>
                  {humanizeState(item.state)}
                </span>
              </Link>
            ))}
          </div>
        </div>
      </section>

      {/* Ramp Ladder + Readiness Metrics & Controls */}
      <div className="two-col">
        <section className="panel" aria-labelledby="ramp-heading">
          <div className="panel-header">
            <h2 id="ramp-heading" className="panel-title">
              <Gauge size={15} />
              Phase 4 Concurrency Ramp Gate
            </h2>
            <StatusBadge value={decision.action} label={`recommendation: ${decision.action}`} />
          </div>
          <div className="panel-body" style={{ display: "grid", gap: "16px" }}>
            <div className="ladder-track" role="group" aria-label="Concurrency ramp ladder">
              {readiness.ladder.map((rung) => {
                const isCurrent = rung === currentConcurrency;
                const isRec = rung === decision.recommended_concurrency;
                return (
                  <button
                    key={rung}
                    type="button"
                    id={`ramp-rung-${rung}`}
                    className={`ladder-rung ${isCurrent ? "current" : ""} ${isRec && !isCurrent ? "recommended" : ""}`}
                    onClick={() => selectRung(rung)}
                  >
                    <span className="ladder-num">{rung}</span>
                    <span className="ladder-label">
                      {isCurrent ? "Current rung" : isRec ? "Recommended" : "parallel"}
                    </span>
                  </button>
                );
              })}
            </div>

            <div className="kpi-grid" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(155px, 1fr))" }}>
              <div className="kpi-card" style={{ background: "var(--bg-surface-subtle)", boxShadow: "none" }}>
                <span className="kpi-label">p50 / p95 Wave Latency</span>
                <span className="kpi-value" style={{ fontSize: "17px" }}>
                  {formatDuration(metrics.p50_wave_latency_seconds)} / {formatDuration(metrics.p95_wave_latency_seconds)}
                </span>
                <span className="kpi-footnote">gate pass → merged</span>
              </div>
              <div className="kpi-card" style={{ background: "var(--bg-surface-subtle)", boxShadow: "none" }}>
                <span className="kpi-label">Missed Conflict Rate</span>
                <span className="kpi-value" style={{ fontSize: "17px" }}>
                  {formatPercent(metrics.missed_conflict_rate)}
                </span>
                <span className="kpi-footnote">
                  max ≤ {formatPercent(readiness.thresholds.max_missed_conflict_rate, 0)}
                </span>
              </div>
              <div className="kpi-card" style={{ background: "var(--bg-surface-subtle)", boxShadow: "none" }}>
                <span className="kpi-label">Revert / Holdout Fail</span>
                <span className="kpi-value" style={{ fontSize: "17px" }}>
                  {formatPercent(metrics.revert_rate)} / {formatPercent(metrics.holdout_failure_rate)}
                </span>
                <span className="kpi-footnote">
                  max revert ≤ {formatPercent(readiness.thresholds.max_revert_rate, 0)}
                </span>
              </div>
              <div className="kpi-card" style={{ background: "var(--bg-surface-subtle)", boxShadow: "none" }}>
                <span className="kpi-label">Cost / Merged PR</span>
                <span className="kpi-value" style={{ fontSize: "17px" }}>
                  {formatCompactTokens(metrics.tokens_per_merged_pr)} tok
                </span>
                <span className="kpi-footnote">
                  {formatDuration(metrics.compute_seconds_per_merged_pr)} compute
                </span>
              </div>
            </div>

            <div>
              <div className="kpi-label" style={{ marginBottom: "6px" }}>
                Gate Decision Evidence
              </div>
              <div style={{ display: "flex", flexWrap: "wrap", gap: "6px" }}>
                {decision.reasons.map((reason) => (
                  <code key={reason} className="badge badge-neutral">
                    {reason}
                  </code>
                ))}
              </div>
            </div>
          </div>
        </section>

        {/* Right Column: Provider Semaphores + Mutating Operator Controls */}
        <div style={{ display: "grid", gap: "16px" }}>
          <section className="panel" aria-labelledby="providers-heading">
            <div className="panel-header">
              <h2 id="providers-heading" className="panel-title">
                <Cpu size={15} />
                Per-Provider Concurrency Semaphores
              </h2>
              <span className="panel-meta">Temporal task queues</span>
            </div>
            <div className="panel-body" style={{ display: "grid", gap: "12px" }}>
              {overview.providers.map((p) => {
                const pct = Math.round(p.utilization * 100);
                const barClass = pct >= 85 ? "danger" : pct >= 60 ? "warning" : "";
                return (
                  <div key={p.provider} style={{ display: "grid", gap: "5px" }}>
                    <div style={{ display: "flex", justifyContent: "space-between", fontSize: "13px" }}>
                      <strong className="mono">{p.provider}</strong>
                      <span className="mono" style={{ color: "var(--ink-secondary)" }}>
                        {p.active_runs} / {p.max_concurrent_runs} ({pct}%)
                      </span>
                    </div>
                    <div className="bar-track">
                      <div className={`bar-fill ${barClass}`} style={{ width: `${Math.min(100, Math.max(pct, p.active_runs > 0 ? 4 : 0))}%` }} />
                    </div>
                  </div>
                );
              })}
            </div>
          </section>

          <section className="panel" aria-labelledby="breaker-controls-heading">
            <div className="panel-header">
              <h2 id="breaker-controls-heading" className="panel-title">
                {breaker.state === "open" ? <ShieldAlert size={15} /> : <ShieldCheck size={15} />}
                Circuit Breaker & Maintenance Controls
              </h2>
              <StatusBadge value={breaker.state} />
            </div>
            <div className="panel-body" style={{ display: "grid", gap: "12px" }}>
              {breaker.reason && (
                <div style={{ fontSize: "12.5px", color: "var(--ink-secondary)" }}>
                  Last reason: <span className="mono">{breaker.reason}</span>
                  {breaker.updated_by ? ` (by ${breaker.updated_by})` : ""}
                </div>
              )}

              <Form method="post" style={{ display: "flex", gap: "8px", flexWrap: "wrap", alignItems: "center" }}>
                <input
                  id="breaker-reason-input"
                  name="reason"
                  type="text"
                  className="input"
                  style={{ flex: "1 1 180px" }}
                  placeholder={breaker.state === "open" ? "Reset reason (e.g. provider healthy)" : "Trip reason (e.g. 429 storm)"}
                />
                {breaker.state === "open" ? (
                  <button
                    id="reset-breaker-btn"
                    type="submit"
                    name="intent"
                    value="reset_breaker"
                    className="btn btn-success btn-sm"
                    disabled={busy}
                  >
                    Reset Breaker
                  </button>
                ) : (
                  <button
                    id="trip-breaker-btn"
                    type="submit"
                    name="intent"
                    value="trip_breaker"
                    className="btn btn-danger btn-sm"
                    disabled={busy}
                  >
                    Trip Breaker (Pause Dispatch)
                  </button>
                )}
              </Form>

              <hr style={{ border: 0, borderTop: "1px solid var(--border-subtle)", margin: "2px 0" }} />

              <Form method="post" style={{ display: "flex", gap: "8px", flexWrap: "wrap", alignItems: "center" }}>
                <input type="hidden" name="intent" value="trigger_archive" />
                <input type="hidden" name="repo_id" value={String(overview.repos[0]?.id ?? 1)} />
                <label htmlFor="archive-keep-recent" style={{ fontSize: "12px", color: "var(--ink-secondary)" }}>
                  Keep recent deltas:
                </label>
                <input
                  id="archive-keep-recent"
                  name="keep_recent"
                  type="number"
                  className="input input-mono"
                  style={{ width: "84px" }}
                  defaultValue={15}
                  min={1}
                  max={500}
                />
                <button id="trigger-archive-btn" type="submit" className="btn btn-sm" disabled={busy}>
                  <Archive size={13} />
                  Run DeltaArchiveWorkflow
                </button>
              </Form>
            </div>
          </section>
        </div>
      </div>

      {/* Recent Audit Activity */}
      <section className="panel" aria-labelledby="recent-audit-heading">
        <div className="panel-header">
          <h2 id="recent-audit-heading" className="panel-title">
            Recent Control-Plane Audit Events
          </h2>
          <Link to="/audit" className="btn btn-ghost btn-sm">
            View Full Audit Stream →
          </Link>
        </div>
        <div className="panel-body-flush table-wrap">
          {recentAudit.length === 0 ? (
            <div className="empty-state">No operational audit events recorded yet.</div>
          ) : (
            <table className="data-table">
              <thead>
                <tr>
                  <th>Event</th>
                  <th>Actor</th>
                  <th>Ticket</th>
                  <th>When</th>
                </tr>
              </thead>
              <tbody>
                {recentAudit.map((ev, idx) => (
                  <tr key={ev.id ?? `${ev.event_type}-${idx}`}>
                    <td className="mono">{ev.event_type}</td>
                    <td className="mono">{ev.actor}</td>
                    <td className="mono">
                      {ev.ticket_id ? <Link to={`/tickets/${ev.ticket_id}`}>#{ev.ticket_id}</Link> : "system"}
                    </td>
                    <td className="mono" style={{ color: "var(--ink-muted)" }}>
                      {formatRelativeAge(ev.created_at, serverNowMs)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </section>
    </>
  );
}
