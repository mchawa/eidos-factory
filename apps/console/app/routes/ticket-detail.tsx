import { Form, Link, useActionData, useNavigation } from "react-router";
import {
  ArrowLeft,
  CheckCircle2,
  ExternalLink,
  Flag,
  Lock,
  RotateCcw,
  ShieldCheck,
  Terminal,
  Unlock,
  XCircle,
} from "lucide-react";

import type { Route } from "./+types/ticket-detail";
import { StatusBadge } from "~/components/StatusBadge";
import { ConsoleApiError, createConsoleApiClient } from "~/lib/api.server";
import {
  formatCompactTokens,
  formatDuration,
  formatRelativeAge,
  humanizeState,
  shortHash,
  TICKET_PIPELINE_STAGES,
} from "~/lib/format";
import { requireOperatorSession } from "~/lib/session.server";

export const meta: Route.MetaFunction = ({ loaderData }) => [
  { title: loaderData?.detail ? `Ticket #${loaderData.detail.ticket.id} — Eidos Factory Console` : "Ticket Inspector" },
  { name: "description", content: "Detailed ticket lifecycle inspector, worker runs, delta locks, and operator recovery controls." },
];

export async function loader({ request, params }: Route.LoaderArgs) {
  const session = await requireOperatorSession(request);
  const ticketId = Number(params.ticketId);
  if (!Number.isInteger(ticketId) || ticketId < 1) {
    throw new Response("Invalid ticket ID", { status: 400 });
  }
  const client = createConsoleApiClient({ actor: session.actor });
  try {
    const [detail, config] = await Promise.all([client.getTicketDetail(ticketId), client.getConfig()]);
    return { detail, config, serverNowMs: Date.now() };
  } catch (err) {
    if (err instanceof ConsoleApiError && err.status === 404) {
      throw new Response(`Ticket #${ticketId} not found`, { status: 404 });
    }
    throw err;
  }
}

export async function action({ request, params }: Route.ActionArgs) {
  const session = await requireOperatorSession(request);
  const ticketId = Number(params.ticketId);
  if (!Number.isInteger(ticketId) || ticketId < 1) {
    return Response.json({ error: "Invalid ticket ID." }, { status: 400 });
  }
  const formData = await request.formData();
  const intent = String(formData.get("intent") || "");
  const client = createConsoleApiClient({ actor: session.actor });

  try {
    if (intent === "approve_spec") {
      const contractHash = String(formData.get("contract_hash") || "").trim();
      await client.approveSpec(ticketId, { contract_hash: contractHash, post_forge_status: true });
      return { ok: true, message: `Spec approved for ticket #${ticketId} and Temporal workflow signaled.` };
    }
    if (intent === "cancel_ticket") {
      const reason = String(formData.get("reason") || "Cancelled from Ticket Inspector").trim();
      const res = await client.cancelTicket(ticketId, reason);
      return { ok: true, message: `Cancelled ticket #${ticketId} and released ${res.released_locks} lock(s).` };
    }
    if (intent === "retry_ticket") {
      const provider = String(formData.get("provider") || "").trim() || undefined;
      const model = String(formData.get("model") || "").trim() || undefined;
      const res = await client.retryTicket(ticketId, { provider, model });
      return { ok: true, message: `Retried ticket #${ticketId} on workflow ${res.workflow_id}.` };
    }
    if (intent === "release_locks") {
      const reason = String(formData.get("reason") || "Manual operator lock override").trim();
      const res = await client.releaseTicketLocks(ticketId, reason);
      return { ok: true, message: `Force-released ${res.released_count} active lock(s).` };
    }
    if (intent === "update_flags") {
      const missedConflict = formData.get("missed_conflict") === "on";
      const reverted = formData.get("reverted") === "on";
      await client.updateTicketFlags(ticketId, {
        missed_conflict: missedConflict,
        ...(formData.has("allow_reverted") ? { reverted } : {}),
      });
      return { ok: true, message: "Updated readiness metric flags for ticket." };
    }
    return Response.json({ error: `Unsupported action: ${intent}` }, { status: 400 });
  } catch (err) {
    const message = err instanceof ConsoleApiError ? err.message : "Operation failed.";
    return Response.json({ error: message }, { status: err instanceof ConsoleApiError ? err.status : 500 });
  }
}

export default function TicketDetailPage({ loaderData }: Route.ComponentProps) {
  const { detail, config, serverNowMs } = loaderData;
  const { ticket, worker_runs, locks, children, audit_events } = detail;
  const actionData = useActionData<{ ok?: boolean; message?: string; error?: string }>();
  const navigation = useNavigation();
  const busy = navigation.state !== "idle";

  const stageIndex = TICKET_PIPELINE_STAGES.indexOf(ticket.state);
  const activeLocksCount = locks.filter((l) => l.lock_state !== "released").length;
  const retryable = ticket.state === "failed" || ticket.state === "blocked" || ticket.state === "cancelled";
  const cancellable = ticket.state !== "merged" && ticket.state !== "cancelled";
  const providers = Object.keys(config.x_eidos.providers);

  return (
    <>
      <div className="page-header">
        <div>
          <div style={{ display: "flex", alignItems: "center", gap: "8px", marginBottom: "6px" }}>
            <Link to="/tickets" className="btn btn-ghost btn-sm" style={{ paddingLeft: 0 }}>
              <ArrowLeft size={14} />
              Tickets
            </Link>
            <span className="mono" style={{ color: "var(--ink-muted)" }}>
              #{ticket.id}
            </span>
            <StatusBadge value={ticket.state} />
            <span className="badge badge-neutral">{ticket.mode}</span>
            {ticket.dlt_id && <span className="badge badge-info">{ticket.dlt_id}</span>}
            {ticket.exp_id && <span className="badge badge-info">{ticket.exp_id}</span>}
          </div>
          <h1 className="page-title">{ticket.title}</h1>
          <p className="page-subtitle mono">
            {ticket.repo_slug} · branch {ticket.branch_name || "pending"} · priority P{ticket.priority} · attempts{" "}
            {ticket.attempts}/{ticket.max_attempts}
          </p>
        </div>

        <div className="header-actions">
          {ticket.pr_url && (
            <a href={ticket.pr_url} target="_blank" rel="noreferrer" className="btn btn-sm">
              Open PR #{ticket.pr_number}
              <ExternalLink size={13} />
            </a>
          )}
        </div>
      </div>

      {actionData?.message && (
        <div className="banner banner-success" role="status" id="ticket-detail-feedback">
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

      {/* Stage Stepper */}
      <section className="panel">
        <div className="panel-body" style={{ padding: "12px 16px" }}>
          <div className="stepper" aria-label="Workflow lifecycle progression">
            {TICKET_PIPELINE_STAGES.map((stage, idx) => {
              const statusClass =
                stageIndex === -1
                  ? ""
                  : idx < stageIndex
                    ? "done"
                    : idx === stageIndex
                      ? "current"
                      : "";
              return (
                <span key={stage} className={`step-pill ${statusClass}`}>
                  {idx + 1}. {humanizeState(stage)}
                </span>
              );
            })}
          </div>
        </div>
      </section>

      {/* Operator Controls + Metadata */}
      <div className="two-col">
        <section className="panel" aria-labelledby="ticket-controls-heading">
          <div className="panel-header">
            <h2 id="ticket-controls-heading" className="panel-title">
              Operator Lifecycle Controls
            </h2>
            <span className="panel-meta">All mutations logged in audit_events</span>
          </div>
          <div className="panel-body" style={{ display: "grid", gap: "14px" }}>
            {ticket.state === "awaiting_spec_approval" && ticket.approved_contract_hash && (
              <div className="banner banner-warning" style={{ flexWrap: "wrap" }}>
                <div>
                  <strong>Draft SpecDelta awaiting approval</strong>
                  <div className="mono" style={{ fontSize: "11.5px", marginTop: "2px" }}>
                    SHA-256: {ticket.approved_contract_hash}
                  </div>
                </div>
                <Form method="post">
                  <input type="hidden" name="intent" value="approve_spec" />
                  <input type="hidden" name="contract_hash" value={ticket.approved_contract_hash} />
                  <button id="detail-approve-spec-btn" type="submit" className="btn btn-success btn-sm" disabled={busy}>
                    <ShieldCheck size={14} />
                    Approve Spec
                  </button>
                </Form>
              </div>
            )}

            <div style={{ display: "flex", gap: "8px", flexWrap: "wrap", alignItems: "center" }}>
              {cancellable && (
                <Form key={`cancel-${ticket.id}`} method="post" style={{ display: "flex", gap: "6px", alignItems: "center" }}>
                  <input type="hidden" name="intent" value="cancel_ticket" />
                  <input
                    name="reason"
                    type="text"
                    className="input"
                    style={{ width: "200px" }}
                    placeholder="Cancellation reason..."
                  />
                  <button id="detail-cancel-btn" type="submit" className="btn btn-danger btn-sm" disabled={busy}>
                    <XCircle size={13} />
                    Cancel Ticket
                  </button>
                </Form>
              )}

              {activeLocksCount > 0 && (
                <Form method="post">
                  <input type="hidden" name="intent" value="release_locks" />
                  <input type="hidden" name="reason" value="Operator manual lock release from Ticket Inspector" />
                  <button id="detail-release-locks-btn" type="submit" className="btn btn-sm" disabled={busy}>
                    <Unlock size={13} />
                    Force Release {activeLocksCount} Lock(s)
                  </button>
                </Form>
              )}
            </div>

            {retryable && (
              <Form
                key={`retry-${ticket.id}-${worker_runs[0]?.id ?? 0}`}
                method="post"
                style={{
                  display: "flex",
                  gap: "8px",
                  flexWrap: "wrap",
                  alignItems: "center",
                  padding: "10px",
                  borderRadius: "var(--radius-sm)",
                  background: "var(--bg-surface-subtle)",
                }}
              >
                <input type="hidden" name="intent" value="retry_ticket" />
                <select name="provider" className="select" style={{ width: "auto" }} defaultValue={providers[0] || "anthropic"}>
                  {providers.map((p) => (
                    <option key={p} value={p}>
                      {p}
                    </option>
                  ))}
                </select>
                <input
                  name="model"
                  type="text"
                  className="input input-mono"
                  style={{ width: "190px" }}
                  defaultValue={worker_runs[0]?.model || "claude-sonnet-4-6"}
                />
                <button id="detail-retry-btn" type="submit" className="btn btn-primary btn-sm" disabled={busy}>
                  <RotateCcw size={13} />
                  Retry Ticket
                </button>
              </Form>
            )}

            {/* Readiness Metric Outcome Flags */}
            <Form
              key={`flags-${ticket.id}-${ticket.missed_conflict}-${ticket.reverted}-${ticket.state}`}
              method="post"
              style={{
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                gap: "12px",
                flexWrap: "wrap",
                paddingTop: "8px",
                borderTop: "1px solid var(--border-subtle)",
              }}
            >
              <input type="hidden" name="intent" value="update_flags" />
              {ticket.state === "merged" && <input type="hidden" name="allow_reverted" value="1" />}
              <div style={{ display: "flex", gap: "14px", flexWrap: "wrap" }}>
                <label style={{ display: "inline-flex", alignItems: "center", gap: "6px", fontSize: "13px" }}>
                  <input
                    id="flag-missed-conflict"
                    type="checkbox"
                    name="missed_conflict"
                    defaultChecked={ticket.missed_conflict}
                  />
                  Missed conflict (blast-radius gap)
                </label>
                <label
                  style={{
                    display: "inline-flex",
                    alignItems: "center",
                    gap: "6px",
                    fontSize: "13px",
                    opacity: ticket.state === "merged" ? 1 : 0.55,
                  }}
                >
                  <input
                    id="flag-reverted"
                    type="checkbox"
                    name="reverted"
                    defaultChecked={ticket.reverted}
                    disabled={ticket.state !== "merged"}
                  />
                  Reverted post-merge
                </label>
              </div>
              <button id="detail-save-flags-btn" type="submit" className="btn btn-sm" disabled={busy}>
                <Flag size={13} />
                Save Metric Flags
              </button>
            </Form>
          </div>
        </section>

        <section className="panel" aria-labelledby="ticket-meta-heading">
          <div className="panel-header">
            <h2 id="ticket-meta-heading" className="panel-title">
              Contract & Governance Metadata
            </h2>
          </div>
          <div className="panel-body" style={{ display: "grid", gap: "10px", fontSize: "13px" }}>
            <div>
              <span className="kpi-label">Approved Contract Hash</span>
              <div className="mono" style={{ wordBreak: "break-all", marginTop: "2px" }}>
                {ticket.approved_contract_hash || "—"}
              </div>
            </div>
            <div className="two-col-even" style={{ gap: "10px" }}>
              <div>
                <span className="kpi-label">Approved By</span>
                <div className="mono">{ticket.approved_by || "—"}</div>
              </div>
              <div>
                <span className="kpi-label">Base Commit SHA</span>
                <div className="mono">{shortHash(ticket.base_commit_sha, 12)}</div>
              </div>
            </div>
            {ticket.parent_ticket_id && (
              <div>
                <span className="kpi-label">Parent Exploration / Ticket</span>
                <div>
                  <Link to={`/tickets/${ticket.parent_ticket_id}`} className="mono">
                    #{ticket.parent_ticket_id}
                  </Link>
                </div>
              </div>
            )}
            {children.length > 0 && (
              <div>
                <span className="kpi-label">Spawned Child Tickets</span>
                <div style={{ display: "flex", gap: "6px", flexWrap: "wrap", marginTop: "4px" }}>
                  {children.map((c) => (
                    <Link key={c.id} to={`/tickets/${c.id}`} className="badge badge-info">
                      #{c.id} {c.dlt_id || c.title.slice(0, 24)}
                    </Link>
                  ))}
                </div>
              </div>
            )}
            {ticket.body && (
              <div>
                <span className="kpi-label">Task Brief</span>
                <pre className="code-block" style={{ marginTop: "4px" }}>
                  {ticket.body}
                </pre>
              </div>
            )}
          </div>
        </section>
      </div>

      {/* Worker Runs Table */}
      <section className="panel" aria-labelledby="worker-runs-heading">
        <div className="panel-header">
          <h2 id="worker-runs-heading" className="panel-title">
            <Terminal size={15} />
            Sandboxed Worker Runs ({worker_runs.length})
          </h2>
        </div>
        <div className="panel-body-flush table-wrap">
          {worker_runs.length === 0 ? (
            <div className="empty-state">No sandboxed harness executions recorded yet.</div>
          ) : (
            <table className="data-table">
              <thead>
                <tr>
                  <th>Run</th>
                  <th>Stage</th>
                  <th>Provider / Model</th>
                  <th>Harness / Sandbox</th>
                  <th>Exit</th>
                  <th>Tokens</th>
                  <th>Duration</th>
                  <th>Patch SHA</th>
                </tr>
              </thead>
              <tbody>
                {worker_runs.map((run) => (
                  <tr key={run.id}>
                    <td className="mono">#{run.id}</td>
                    <td>
                      <span className="badge badge-info">{run.stage}</span>
                    </td>
                    <td className="mono">
                      {run.provider} / {run.model}
                    </td>
                    <td className="mono">
                      {run.harness}
                      {run.sandbox_name ? ` · ${run.sandbox_name}` : ""}
                    </td>
                    <td>
                      {run.exit_code === null ? (
                        <StatusBadge value="building" label="running" />
                      ) : (
                        <StatusBadge value={run.exit_code === 0 ? "merged" : "failed"} label={`exit ${run.exit_code}`} />
                      )}
                    </td>
                    <td className="mono">{formatCompactTokens(run.total_tokens)}</td>
                    <td className="mono">{formatDuration(run.duration_seconds)}</td>
                    <td className="mono">{shortHash(run.patch_sha256, 10)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </section>

      {/* Locks + Scoped Audit */}
      <div style={{ display: "grid", gap: "16px" }}>
        <section className="panel" aria-labelledby="ticket-locks-heading">
          <div className="panel-header">
            <h2 id="ticket-locks-heading" className="panel-title">
              <Lock size={15} />
              Delta Locks ({locks.length})
            </h2>
          </div>
          <div className="panel-body-flush table-wrap">
            {locks.length === 0 ? (
              <div className="empty-state">No delta_locks entries for this ticket.</div>
            ) : (
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Scope Key</th>
                    <th>Kind</th>
                    <th>Op</th>
                    <th>State</th>
                  </tr>
                </thead>
                <tbody>
                  {locks.map((lk, idx) => (
                    <tr key={`${lk.scope_kind}-${lk.scope_key}-${idx}`}>
                      <td className="mono">{lk.scope_key}</td>
                      <td className="mono">{lk.scope_kind}</td>
                      <td className="mono">{lk.operation}</td>
                      <td>
                        <StatusBadge
                          value={lk.lock_state === "held" ? "building" : lk.lock_state === "declared" ? "waiting_lock" : "merged"}
                          label={lk.lock_state}
                        />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </section>

        <section className="panel" aria-labelledby="ticket-audit-heading">
          <div className="panel-header">
            <h2 id="ticket-audit-heading" className="panel-title">
              Scoped Audit Events ({audit_events.length})
            </h2>
          </div>
          <div className="panel-body-flush table-wrap">
            {audit_events.length === 0 ? (
              <div className="empty-state">No audit events recorded for this ticket.</div>
            ) : (
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Event</th>
                    <th>Actor</th>
                    <th>When</th>
                  </tr>
                </thead>
                <tbody>
                  {audit_events.map((ev, idx) => (
                    <tr key={ev.id ?? `${ev.event_type}-${idx}`}>
                      <td className="mono">{ev.event_type}</td>
                      <td className="mono">{ev.actor}</td>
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
      </div>
    </>
  );
}
