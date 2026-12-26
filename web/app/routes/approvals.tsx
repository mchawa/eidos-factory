import { Form, Link, useActionData, useNavigation } from "react-router";
import { AlertTriangle, CheckCircle2, CheckSquare, ExternalLink, ShieldCheck, XCircle } from "lucide-react";

import type { Route } from "./+types/approvals";
import { StatusBadge } from "~/components/StatusBadge";
import { ConsoleApiError, createConsoleApiClient } from "~/lib/api.server";
import { formatRelativeAge, shortHash } from "~/lib/format";
import { requireOperatorSession } from "~/lib/session.server";

export const meta: Route.MetaFunction = () => [
  { title: "Spec Approval Inbox — Eidos Factory Console" },
  { name: "description", content: "Triage Option 1 Draft PR SpecDeltas awaiting_spec_approval with SHA-256 contract-hash verification." },
];

export async function loader({ request }: Route.LoaderArgs) {
  const session = await requireOperatorSession(request);
  const client = createConsoleApiClient({ actor: session.actor });
  const [ticketsResp, lockGraph] = await Promise.all([
    client.listTickets({ state: "awaiting_spec_approval", limit: 500 }),
    client.getLockGraph(),
  ]);

  // Sort oldest-updated first so longest-waiting specs surface at the top of the inbox.
  const pending = [...ticketsResp.items].sort(
    (a, b) => Date.parse(a.updated_at) - Date.parse(b.updated_at),
  );

  const heldLocks = lockGraph.locks.filter((l) => l.lock_state === "held");
  const collidingScopesByTicket: Record<number, string[]> = {};
  for (const ticket of pending) {
    const declared = ticket.active_locks || [];
    const colliding = new Set<string>();
    for (const lk of declared) {
      const hasConflict = heldLocks.some(
        (h) =>
          h.repo_id === ticket.repo_id &&
          h.scope_key === lk.scope_key &&
          h.ticket_id !== ticket.id &&
          (h.operation !== "read_guard" || lk.operation !== "read_guard"),
      );
      if (hasConflict) {
        colliding.add(lk.scope_key);
      }
    }
    if (colliding.size > 0) {
      collidingScopesByTicket[ticket.id] = Array.from(colliding);
    }
  }

  return {
    pending,
    collidingScopesByTicket,
    serverNowMs: Date.now(),
  };
}

export async function action({ request }: Route.ActionArgs) {
  const session = await requireOperatorSession(request);
  const formData = await request.formData();
  const intent = String(formData.get("intent") || "");
  const ticketId = Number(formData.get("ticket_id") || "0");
  const client = createConsoleApiClient({ actor: session.actor });

  if (!Number.isInteger(ticketId) || ticketId < 1) {
    return Response.json({ error: "Invalid ticket ID." }, { status: 400 });
  }

  try {
    if (intent === "approve_spec") {
      const contractHash = String(formData.get("contract_hash") || "").trim();
      const postForgeStatus = formData.get("post_forge_status") !== "false";
      const res = await client.approveSpec(ticketId, {
        contract_hash: contractHash,
        post_forge_status: postForgeStatus,
      });
      return {
        ok: true,
        message: `Approved ticket #${ticketId} (${shortHash(contractHash)})${res.forge_status_posted ? " and updated Forge commit status." : "."}`,
      };
    }
    if (intent === "cancel_ticket") {
      const reason = String(formData.get("reason") || "Rejected in Approval Inbox").trim();
      await client.cancelTicket(ticketId, reason);
      return { ok: true, message: `Cancelled ticket #${ticketId} and released associated locks.` };
    }
    return Response.json({ error: `Unknown intent: ${intent}` }, { status: 400 });
  } catch (err) {
    const message = err instanceof ConsoleApiError ? err.message : "Approval operation failed.";
    return Response.json({ error: message }, { status: err instanceof ConsoleApiError ? err.status : 500 });
  }
}

export default function ApprovalInboxPage({ loaderData }: Route.ComponentProps) {
  const { pending, collidingScopesByTicket, serverNowMs } = loaderData;
  const actionData = useActionData<{ ok?: boolean; message?: string; error?: string }>();
  const navigation = useNavigation();
  const busy = navigation.state !== "idle";

  return (
    <>
      <div className="page-header">
        <div>
          <h1 className="page-title">Spec Approval Inbox</h1>
          <p className="page-subtitle">
            Option 1 Draft PRs awaiting human <code className="mono">spec:approved</code> verification bound to canonical SHA-256 contract hashes.
          </p>
        </div>
        <div className="header-actions">
          <StatusBadge value={pending.length > 0 ? "awaiting_spec_approval" : "merged"} label={`${pending.length} pending`} />
        </div>
      </div>

      {actionData?.message && (
        <div className="banner banner-success" role="status" id="approval-feedback">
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

      {pending.length === 0 ? (
        <section className="panel">
          <div className="empty-state">
            <CheckSquare size={28} />
            <strong>Approval Inbox Clear</strong>
            <span>No tickets are currently blocked in awaiting_spec_approval.</span>
            <Link to="/tickets" className="btn btn-sm" style={{ marginTop: "6px" }}>
              Browse Tickets Queue
            </Link>
          </div>
        </section>
      ) : (
        <div style={{ display: "grid", gap: "12px" }}>
          {pending.map((ticket) => {
            const locks = ticket.active_locks || [];
            const collidingSet = new Set(collidingScopesByTicket[ticket.id] || []);
            const collisions = locks.filter((lk) => collidingSet.has(lk.scope_key));
            const hasValidHash = Boolean(ticket.approved_contract_hash && ticket.approved_contract_hash.length === 64);

            return (
              <article key={ticket.id} className="panel" id={`approval-card-${ticket.id}`}>
                <div className="panel-header">
                  <div style={{ display: "flex", alignItems: "center", gap: "10px", flexWrap: "wrap" }}>
                    <Link to={`/tickets/${ticket.id}`} className="mono" style={{ fontWeight: 700 }}>
                      #{ticket.id}
                    </Link>
                    <Link to={`/tickets/${ticket.id}`} style={{ fontWeight: 600, color: "var(--ink-primary)" }}>
                      {ticket.title}
                    </Link>
                    {ticket.dlt_id && <span className="badge badge-info">{ticket.dlt_id}</span>}
                    {ticket.pr_number && <span className="badge badge-neutral">PR #{ticket.pr_number}</span>}
                  </div>
                  <span className="panel-meta">waiting since {formatRelativeAge(ticket.updated_at, serverNowMs)}</span>
                </div>

                <div className="panel-body" style={{ display: "grid", gap: "12px" }}>
                  <div
                    style={{
                      display: "grid",
                      gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))",
                      gap: "10px",
                      fontSize: "12.5px",
                    }}
                  >
                    <div>
                      <span className="kpi-label">Repository / Branch</span>
                      <div className="mono" style={{ marginTop: "2px" }}>
                        {ticket.repo_slug} · {ticket.branch_name || "—"}
                      </div>
                    </div>
                    <div>
                      <span className="kpi-label">Canonical Contract Hash (SHA-256)</span>
                      <div className="mono" style={{ marginTop: "2px", wordBreak: "break-all" }}>
                        {ticket.approved_contract_hash || "missing"}
                      </div>
                    </div>
                  </div>

                  {locks.length > 0 && (
                    <div style={{ display: "flex", alignItems: "center", gap: "6px", flexWrap: "wrap" }}>
                      <span className="kpi-label" style={{ marginRight: "4px" }}>
                        Declared Scopes:
                      </span>
                      {locks.map((lk) => (
                        <StatusBadge
                          key={`${lk.scope_kind}-${lk.scope_key}`}
                          value={collidingSet.has(lk.scope_key) ? "blocked" : "queued"}
                          label={`${lk.scope_key} (${lk.operation})`}
                        />
                      ))}
                    </div>
                  )}

                  {collisions.length > 0 && (
                    <div className="banner banner-warning" style={{ padding: "8px 10px", justifyContent: "flex-start" }}>
                      <AlertTriangle size={15} style={{ flexShrink: 0 }} />
                      <span>
                        <strong>{collisions.length} overlapping held lock(s):</strong> approving will queue this ticket in{" "}
                        <code className="mono">waiting_lock</code> until active holder PRs merge.
                      </span>
                    </div>
                  )}

                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: "10px", flexWrap: "wrap" }}>
                    <div style={{ display: "flex", gap: "8px", flexWrap: "wrap" }}>
                      {ticket.pr_url && (
                        <a href={ticket.pr_url} target="_blank" rel="noreferrer" className="btn btn-sm">
                          Open Draft PR #{ticket.pr_number}
                          <ExternalLink size={13} />
                        </a>
                      )}
                      <Link to={`/tickets/${ticket.id}`} className="btn btn-sm">
                        Inspect Ticket
                      </Link>
                    </div>

                    <div style={{ display: "flex", gap: "8px", flexWrap: "wrap" }}>
                      <Form method="post">
                        <input type="hidden" name="intent" value="cancel_ticket" />
                        <input type="hidden" name="ticket_id" value={ticket.id} />
                        <button
                          id={`reject-spec-${ticket.id}`}
                          type="submit"
                          className="btn btn-danger btn-sm"
                          disabled={busy}
                        >
                          <XCircle size={13} />
                          Cancel Ticket
                        </button>
                      </Form>

                      <Form method="post">
                        <input type="hidden" name="intent" value="approve_spec" />
                        <input type="hidden" name="ticket_id" value={ticket.id} />
                        <input type="hidden" name="contract_hash" value={ticket.approved_contract_hash || ""} />
                        <button
                          id={`approve-spec-${ticket.id}`}
                          type="submit"
                          className="btn btn-success btn-sm"
                          disabled={busy || !hasValidHash || !ticket.pr_number}
                          title={
                            hasValidHash
                              ? `Approve contract ${shortHash(ticket.approved_contract_hash)} and signal Temporal`
                              : "Ticket is missing a valid 64-char contract hash"
                          }
                        >
                          <ShieldCheck size={14} />
                          Approve Spec ({shortHash(ticket.approved_contract_hash, 8)})
                        </button>
                      </Form>
                    </div>
                  </div>
                </div>
              </article>
            );
          })}
        </div>
      )}
    </>
  );
}
