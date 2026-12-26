import {
  AlertTriangle,
  CheckCircle2,
  CheckSquare,
  ExternalLink,
  ShieldCheck,
  XCircle,
} from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useFetcher } from "react-router";

import type { Route } from "./+types/approvals";
import { ConfirmActionButton } from "~/components/ConfirmActionButton";
import { StatusBadge } from "~/components/StatusBadge";
import { Alert, AlertDescription } from "~/components/ui/alert";
import { Badge } from "~/components/ui/badge";
import { Button } from "~/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
} from "~/components/ui/card";
import { Empty, EmptyActions, EmptyDescription, EmptyTitle } from "~/components/ui/empty";
import { ConsoleApiError, createConsoleApiClient } from "~/lib/api.server";
import { formatRelativeAge, shortHash } from "~/lib/format";
import { requireOperatorSession } from "~/lib/session.server";
import type { TicketItem } from "~/lib/types";
import { parseIntStrict } from "~/lib/validation";

export const meta: Route.MetaFunction = () => [
  { title: "Spec Approval Inbox — Eidos Factory Console" },
  {
    name: "description",
    content: "Triage Option 1 Draft PR SpecDeltas awaiting_spec_approval with SHA-256 contract-hash verification.",
  },
];

export async function loader({ request }: Route.LoaderArgs) {
  const session = await requireOperatorSession(request);
  const client = createConsoleApiClient({ actor: session.actor });
  const [ticketsResp, lockGraph] = await Promise.all([
    client.listTickets({ state: "awaiting_spec_approval", limit: 500 }),
    client.getLockGraph(),
  ]);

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
      if (hasConflict) colliding.add(lk.scope_key);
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
  const ticketId = parseIntStrict(formData.get("ticket_id"), { min: 1 });
  if (ticketId === null) {
    return Response.json({ error: "Invalid ticket ID." }, { status: 400 });
  }
  const client = createConsoleApiClient({ actor: session.actor });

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
    return Response.json(
      { error: message },
      { status: err instanceof ConsoleApiError ? err.status : 500 },
    );
  }
}

function ApprovalCard({
  ticket,
  collidingScopes,
  serverNowMs,
  onFeedback,
}: {
  ticket: TicketItem;
  collidingScopes: string[];
  serverNowMs: number;
  onFeedback: (msg: { ok: boolean; text: string }) => void;
}) {
  const fetcher = useFetcher<{ ok?: boolean; message?: string; error?: string }>();
  const busy = fetcher.state !== "idle";

  useEffect(() => {
    if (fetcher.state === "idle" && fetcher.data) {
      if (fetcher.data.message) onFeedback({ ok: true, text: fetcher.data.message });
      else if (fetcher.data.error) onFeedback({ ok: false, text: fetcher.data.error });
    }
  }, [fetcher.state, fetcher.data, onFeedback]);

  const locks = ticket.active_locks || [];
  const collidingSet = new Set(collidingScopes);
  const collisions = locks.filter((lk) => collidingSet.has(lk.scope_key));
  const hasValidHash = Boolean(
    ticket.approved_contract_hash && ticket.approved_contract_hash.length === 64,
  );

  return (
    <Card id={`approval-card-${ticket.id}`}>
      <CardHeader>
        <div className="flex flex-wrap items-center gap-2.5">
          <Link to={`/tickets/${ticket.id}`} className="mono font-bold hover:underline">
            #{ticket.id}
          </Link>
          <Link
            to={`/tickets/${ticket.id}`}
            className="font-semibold text-foreground no-underline hover:underline"
          >
            {ticket.title}
          </Link>
          {ticket.dlt_id && <Badge variant="info">{ticket.dlt_id}</Badge>}
          {ticket.pr_number && <Badge variant="neutral">PR #{ticket.pr_number}</Badge>}
        </div>
        <CardDescription>waiting since {formatRelativeAge(ticket.updated_at, serverNowMs)}</CardDescription>
      </CardHeader>

      <CardContent className="flex flex-col gap-3">
        <div className="grid grid-cols-[repeat(auto-fit,minmax(220px,1fr))] gap-2.5 text-[12.5px]">
          <div>
            <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
              Repository / Branch
            </span>
            <div className="mono mt-0.5">
              {ticket.repo_slug} · {ticket.branch_name || "—"}
            </div>
          </div>
          <div>
            <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
              Canonical Contract Hash (SHA-256)
            </span>
            <div className="mono mt-0.5 break-all">
              {ticket.approved_contract_hash || "missing"}
            </div>
          </div>
        </div>

        {locks.length > 0 && (
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="mr-1 text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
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
          <Alert variant="warning" className="justify-start py-2">
            <AlertTriangle />
            <AlertDescription>
              <strong>{collisions.length} overlapping held lock(s):</strong> approving will queue
              this ticket in <code className="mono">waiting_lock</code> until active holder PRs
              merge.
            </AlertDescription>
          </Alert>
        )}

        <div className="flex flex-wrap items-center justify-between gap-2.5">
          <div className="flex flex-wrap gap-2">
            {ticket.pr_url && (
              <Button asChild size="sm">
                <a href={ticket.pr_url} target="_blank" rel="noreferrer">
                  Open Draft PR #{ticket.pr_number}
                  <ExternalLink data-icon="inline-end" />
                </a>
              </Button>
            )}
            <Button asChild size="sm">
              <Link to={`/tickets/${ticket.id}`}>Inspect Ticket</Link>
            </Button>
          </div>

          <div className="flex flex-wrap gap-2">
            <ConfirmActionButton
              id={`reject-spec-${ticket.id}`}
              triggerIcon={<XCircle data-icon="inline-start" />}
              triggerLabel="Cancel Ticket"
              variant="destructive"
              size="sm"
              disabled={busy}
              dialogTitle={`Cancel ticket #${ticket.id}?`}
              dialogDescription="This cancels the workflow, marks the ticket cancelled, and releases any associated delta locks."
              confirmLabel="Cancel Ticket"
              onConfirm={() => {
                fetcher.submit(
                  {
                    intent: "cancel_ticket",
                    ticket_id: String(ticket.id),
                    reason: "Rejected in Approval Inbox",
                  },
                  { method: "post" },
                );
              }}
            />

            <fetcher.Form method="post">
              <input type="hidden" name="intent" value="approve_spec" />
              <input type="hidden" name="ticket_id" value={ticket.id} />
              <input
                type="hidden"
                name="contract_hash"
                value={ticket.approved_contract_hash || ""}
              />
              <Button
                id={`approve-spec-${ticket.id}`}
                type="submit"
                variant="success"
                size="sm"
                disabled={busy || !hasValidHash || !ticket.pr_number}
                title={
                  hasValidHash
                    ? `Approve contract ${shortHash(ticket.approved_contract_hash)} and signal Temporal`
                    : "Ticket is missing a valid 64-char contract hash"
                }
              >
                <ShieldCheck data-icon="inline-start" />
                {busy
                  ? "Submitting…"
                  : `Approve Spec (${shortHash(ticket.approved_contract_hash, 8)})`}
              </Button>
            </fetcher.Form>
          </div>
        </div>
      </CardContent>
    </Card>
  );
}

export default function ApprovalInboxPage({ loaderData }: Route.ComponentProps) {
  const { pending, collidingScopesByTicket, serverNowMs } = loaderData;
  const [feedback, setFeedback] = useState<{ ok: boolean; text: string } | null>(null);

  return (
    <>
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="m-0 text-[21px] font-semibold tracking-[-0.02em] text-foreground">
            Spec Approval Inbox
          </h1>
          <p className="m-0 mt-1 text-[13px] text-ink-secondary">
            Option 1 Draft PRs awaiting human <code className="mono">spec:approved</code>{" "}
            verification bound to canonical SHA-256 contract hashes.
          </p>
        </div>
        <StatusBadge
          value={pending.length > 0 ? "awaiting_spec_approval" : "merged"}
          label={`${pending.length} pending`}
        />
      </div>

      {feedback && (
        <Alert
          variant={feedback.ok ? "success" : "danger"}
          role={feedback.ok ? "status" : "alert"}
          id="approval-feedback"
        >
          {feedback.ok && <CheckCircle2 />}
          <AlertDescription>{feedback.text}</AlertDescription>
        </Alert>
      )}

      {pending.length === 0 ? (
        <Card>
          <Empty>
            <CheckSquare aria-hidden="true" />
            <EmptyTitle>Approval Inbox Clear</EmptyTitle>
            <EmptyDescription>
              No tickets are currently blocked in awaiting_spec_approval.
            </EmptyDescription>
            <EmptyActions>
              <Button asChild size="sm">
                <Link to="/tickets">Browse Tickets Queue</Link>
              </Button>
            </EmptyActions>
          </Empty>
        </Card>
      ) : (
        <div className="flex flex-col gap-3">
          {pending.map((ticket) => (
            <ApprovalCard
              key={ticket.id}
              ticket={ticket}
              collidingScopes={collidingScopesByTicket[ticket.id] || []}
              serverNowMs={serverNowMs}
              onFeedback={setFeedback}
            />
          ))}
        </div>
      )}
    </>
  );
}
