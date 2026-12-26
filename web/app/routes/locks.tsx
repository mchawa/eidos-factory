import { Form, Link, useActionData, useNavigate, useNavigation } from "react-router";
import { CheckCircle2, Flame, Lock, Unlock } from "lucide-react";

import type { Route } from "./+types/locks";
import { LockContentionSvg } from "~/components/LockContentionSvg";
import { StatusBadge } from "~/components/StatusBadge";
import { ConsoleApiError, createConsoleApiClient } from "~/lib/api.server";
import { formatRelativeAge } from "~/lib/format";
import { requireOperatorSession } from "~/lib/session.server";

export const meta: Route.MetaFunction = () => [
  { title: "Conflict & Lock Graph — Eidos Factory Console" },
  { name: "description", content: "Interactive delta_locks contention dependency graph and hot entity diagnostics." },
];

export async function loader({ request }: Route.LoaderArgs) {
  const session = await requireOperatorSession(request);
  const client = createConsoleApiClient({ actor: session.actor });
  const graph = await client.getLockGraph();
  return { graph, serverNowMs: Date.now() };
}

export async function action({ request }: Route.ActionArgs) {
  const session = await requireOperatorSession(request);
  const formData = await request.formData();
  const ticketId = Number(formData.get("ticket_id") || "0");
  const reason = String(formData.get("reason") || "Force released from Conflict Graph").trim();
  if (!Number.isInteger(ticketId) || ticketId < 1) {
    return Response.json({ error: "Invalid ticket ID." }, { status: 400 });
  }
  const client = createConsoleApiClient({ actor: session.actor });
  try {
    const res = await client.releaseTicketLocks(ticketId, reason);
    return { ok: true, message: `Released ${res.released_count} active lock(s) for ticket #${ticketId}.` };
  } catch (err) {
    const message = err instanceof ConsoleApiError ? err.message : "Failed to release locks.";
    return Response.json({ error: message }, { status: err instanceof ConsoleApiError ? err.status : 500 });
  }
}

export default function ConflictGraphPage({ loaderData }: Route.ComponentProps) {
  const { graph, serverNowMs } = loaderData;
  const actionData = useActionData<{ ok?: boolean; message?: string; error?: string }>();
  const navigate = useNavigate();
  const navigation = useNavigation();
  const busy = navigation.state !== "idle";

  return (
    <>
      <div className="page-header">
        <div>
          <h1 className="page-title">Conflict &amp; Lock Dependency Graph</h1>
          <p className="page-subtitle">
            Live cross-PR <code className="mono">delta_locks</code> ledger tracing blocking tickets, contested entities, and serialization chains.
          </p>
        </div>
      </div>

      {actionData?.message && (
        <div className="banner banner-success" role="status" id="locks-feedback">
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

      <section className="kpi-grid">
        <div className="kpi-card">
          <span className="kpi-label">Active Locks</span>
          <span className="kpi-value">{graph.summary.active_lock_count}</span>
          <span className="kpi-footnote">across all open PR branches</span>
        </div>
        <div className="kpi-card">
          <span className="kpi-label">Held Locks</span>
          <span className="kpi-value">{graph.summary.held_count}</span>
          <span className="kpi-footnote">actively executing builders</span>
        </div>
        <div className="kpi-card">
          <span className="kpi-label">Waiting Declarations</span>
          <span className="kpi-value" style={{ color: graph.summary.waiting_count > 0 ? "var(--tone-warning)" : undefined }}>
            {graph.summary.waiting_count}
          </span>
          <span className="kpi-footnote">serialized in waiting_lock</span>
        </div>
        <div className="kpi-card">
          <span className="kpi-label">Blocking Edges</span>
          <span className="kpi-value" style={{ color: graph.summary.blocking_edge_count > 0 ? "var(--tone-danger)" : undefined }}>
            {graph.summary.blocking_edge_count}
          </span>
          <span className="kpi-footnote">active ticket-to-ticket conflicts</span>
        </div>
      </section>

      <section className="panel" aria-labelledby="lock-graph-heading">
        <div className="panel-header">
          <h2 id="lock-graph-heading" className="panel-title">
            <Lock size={15} />
            Contention Topology
          </h2>
          <span className="panel-meta">Click any scope to highlight paths · Click any ticket to inspect</span>
        </div>
        <div className="panel-body">
          {graph.locks.length === 0 ? (
            <div className="empty-state">
              <Lock size={26} />
              <strong>Zero Active Locks</strong>
              <span>No tickets currently hold or wait on delta_locks.</span>
            </div>
          ) : (
            <LockContentionSvg graph={graph} onSelectTicket={(id) => navigate(`/tickets/${id}`)} />
          )}
        </div>
      </section>

      <div style={{ display: "grid", gap: "16px" }}>
        {/* Hot Contention Entities */}
        <section className="panel" aria-labelledby="hot-entities-heading">
          <div className="panel-header">
            <h2 id="hot-entities-heading" className="panel-title">
              <Flame size={15} />
              Hot Contention Entities
            </h2>
            <span className="panel-meta">Sorted by waiting tickets</span>
          </div>
          <div className="panel-body-flush table-wrap">
            {graph.hot_entities.length === 0 ? (
              <div className="empty-state">No contested scopes.</div>
            ) : (
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Scope Key</th>
                    <th>Kind</th>
                    <th>Held</th>
                    <th>Waiting</th>
                    <th>Tickets</th>
                  </tr>
                </thead>
                <tbody>
                  {graph.hot_entities.map((ent, idx) => (
                    <tr key={`${ent.repo_id ?? 0}-${ent.scope_kind}-${ent.scope_key}-${idx}`}>
                      <td className="mono" style={{ fontWeight: 600 }}>
                        {ent.scope_key}
                      </td>
                      <td className="mono">{ent.scope_kind}</td>
                      <td className="mono">{ent.held_count}</td>
                      <td className="mono" style={{ color: ent.waiting_count > 0 ? "var(--tone-warning)" : undefined }}>
                        {ent.waiting_count}
                      </td>
                      <td>
                        <div style={{ display: "flex", gap: "4px", flexWrap: "wrap" }}>
                          {ent.ticket_ids.map((tid) => (
                            <Link key={tid} to={`/tickets/${tid}`} className="badge badge-neutral">
                              #{tid}
                            </Link>
                          ))}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </section>

        {/* Active Lock Ledger with Operator Release Override */}
        <section className="panel" aria-labelledby="lock-ledger-heading">
          <div className="panel-header">
            <h2 id="lock-ledger-heading" className="panel-title">
              Active Lock Ledger &amp; Release Override
            </h2>
          </div>
          <div className="panel-body-flush table-wrap">
            {graph.locks.length === 0 ? (
              <div className="empty-state">Lock ledger is clean.</div>
            ) : (
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Ticket</th>
                    <th>Scope</th>
                    <th>State</th>
                    <th>Age</th>
                    <th style={{ textAlign: "right" }}>Override</th>
                  </tr>
                </thead>
                <tbody>
                  {graph.locks.map((lk, idx) => (
                    <tr key={`${lk.ticket_id}-${lk.scope_key}-${idx}`}>
                      <td>
                        <Link to={`/tickets/${lk.ticket_id}`} className="mono" style={{ fontWeight: 600 }}>
                          #{lk.ticket_id}
                        </Link>
                        <div style={{ fontSize: "11.5px", color: "var(--ink-muted)" }}>{lk.dlt_id || lk.ticket_state}</div>
                      </td>
                      <td>
                        <div className="mono">{lk.scope_key}</div>
                        <div className="mono" style={{ fontSize: "11px", color: "var(--ink-muted)" }}>
                          {lk.operation} · {lk.scope_kind}
                        </div>
                      </td>
                      <td>
                        <StatusBadge value={lk.lock_state === "held" ? "building" : "waiting_lock"} label={lk.lock_state} />
                      </td>
                      <td className="mono" style={{ color: "var(--ink-muted)", fontSize: "12px" }}>
                        {formatRelativeAge(lk.updated_at, serverNowMs)}
                      </td>
                      <td style={{ textAlign: "right" }}>
                        <Form method="post">
                          <input type="hidden" name="ticket_id" value={lk.ticket_id} />
                          <button
                            id={`release-lock-ticket-${lk.ticket_id}-${idx}`}
                            type="submit"
                            className="btn btn-sm"
                            disabled={busy}
                            title={`Force release all locks held/declared by ticket #${lk.ticket_id}`}
                          >
                            <Unlock size={12} />
                            Release
                          </button>
                        </Form>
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
