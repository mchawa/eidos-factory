import { CheckCircle2, Flame, Lock, Unlock } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useFetcher, useNavigate } from "react-router";

import type { Route } from "./+types/locks";
import { ConfirmActionButton } from "~/components/ConfirmActionButton";
import { LockContentionSvg } from "~/components/LockContentionSvg";
import { StatusBadge } from "~/components/StatusBadge";
import { Alert, AlertDescription } from "~/components/ui/alert";
import { badgeVariants } from "~/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "~/components/ui/card";
import { Empty, EmptyDescription, EmptyTitle } from "~/components/ui/empty";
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
import { formatRelativeAge } from "~/lib/format";
import { requireOperatorSession } from "~/lib/session.server";
import type { LockGraphLockRow } from "~/lib/types";
import { cn } from "~/lib/utils";
import { parseIntStrict } from "~/lib/validation";

export const meta: Route.MetaFunction = () => [
  { title: "Conflict & Lock Graph — Eidos Factory Console" },
  {
    name: "description",
    content: "Interactive delta_locks contention dependency graph and hot entity diagnostics.",
  },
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
  const ticketId = parseIntStrict(formData.get("ticket_id"), { min: 1 });
  const reason = String(formData.get("reason") || "Force released from Conflict Graph").trim();
  if (ticketId === null) {
    return Response.json({ error: "Invalid ticket ID." }, { status: 400 });
  }
  const client = createConsoleApiClient({ actor: session.actor });
  try {
    const res = await client.releaseTicketLocks(ticketId, reason);
    return {
      ok: true,
      message: `Released ${res.released_count} active lock(s) for ticket #${ticketId}.`,
    };
  } catch (err) {
    const message = err instanceof ConsoleApiError ? err.message : "Failed to release locks.";
    return Response.json(
      { error: message },
      { status: err instanceof ConsoleApiError ? err.status : 500 },
    );
  }
}

function LockLedgerRow({
  lk,
  idx,
  serverNowMs,
  onFeedback,
}: {
  lk: LockGraphLockRow;
  idx: number;
  serverNowMs: number;
  onFeedback: (msg: { ok?: boolean; text: string }) => void;
}) {
  const fetcher = useFetcher<{ ok?: boolean; message?: string; error?: string }>();
  const busy = fetcher.state !== "idle";

  useEffect(() => {
    if (fetcher.state === "idle" && fetcher.data) {
      if (fetcher.data.message) onFeedback({ ok: true, text: fetcher.data.message });
      else if (fetcher.data.error) onFeedback({ ok: false, text: fetcher.data.error });
    }
  }, [fetcher.state, fetcher.data, onFeedback]);

  return (
    <TableRow>
      <TableCell>
        <Link to={`/tickets/${lk.ticket_id}`} className="mono font-semibold hover:underline">
          #{lk.ticket_id}
        </Link>
        <div className="text-[11.5px] text-muted-foreground">{lk.dlt_id || lk.ticket_state}</div>
      </TableCell>
      <TableCell>
        <div className="mono">{lk.scope_key}</div>
        <div className="mono text-[11px] text-muted-foreground">
          {lk.operation} · {lk.scope_kind}
        </div>
      </TableCell>
      <TableCell>
        <StatusBadge
          value={lk.lock_state === "held" ? "building" : "waiting_lock"}
          label={lk.lock_state}
        />
      </TableCell>
      <TableCell className="mono text-xs text-muted-foreground">
        {formatRelativeAge(lk.updated_at, serverNowMs)}
      </TableCell>
      <TableCell className="text-right">
        <ConfirmActionButton
          id={`release-lock-ticket-${lk.ticket_id}-${idx}`}
          triggerIcon={<Unlock data-icon="inline-start" />}
          triggerLabel={busy ? "Releasing…" : "Release"}
          triggerTitle={`Force release all locks held or declared by ticket #${lk.ticket_id}`}
          variant="outline"
          size="sm"
          disabled={busy}
          dialogTitle={`Force release locks for ticket #${lk.ticket_id}?`}
          dialogDescription={`All held and declared locks for ticket #${lk.ticket_id} will be released immediately, allowing waiting tickets to proceed.`}
          confirmLabel="Force Release"
          onConfirm={() => {
            fetcher.submit({ ticket_id: String(lk.ticket_id) }, { method: "post" });
          }}
        />
      </TableCell>
    </TableRow>
  );
}

export default function ConflictGraphPage({ loaderData }: Route.ComponentProps) {
  const { graph, serverNowMs } = loaderData;
  const navigate = useNavigate();
  const [feedback, setFeedback] = useState<{ ok?: boolean; text: string } | null>(null);

  return (
    <>
      <div>
        <h1 className="m-0 text-[21px] font-semibold tracking-[-0.02em] text-foreground">
          Conflict &amp; Lock Dependency Graph
        </h1>
        <p className="m-0 mt-1 text-[13px] text-ink-secondary">
          Live cross-PR <code className="mono">delta_locks</code> ledger tracing blocking tickets,
          contested entities, and serialization chains.
        </p>
      </div>

      {feedback && (
        <Alert
          variant={feedback.ok ? "success" : "danger"}
          role={feedback.ok ? "status" : "alert"}
          id="locks-feedback"
        >
          {feedback.ok && <CheckCircle2 />}
          <AlertDescription>{feedback.text}</AlertDescription>
        </Alert>
      )}

      <section className="grid grid-cols-[repeat(auto-fit,minmax(170px,1fr))] gap-3">
        <Card>
          <CardContent className="flex flex-col gap-1 px-4 py-3.5">
            <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
              Active Locks
            </span>
            <span className="mono text-2xl font-semibold text-foreground">
              {graph.summary.active_lock_count}
            </span>
            <span className="text-xs text-ink-secondary">across all open PR branches</span>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="flex flex-col gap-1 px-4 py-3.5">
            <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
              Held Locks
            </span>
            <span className="mono text-2xl font-semibold text-foreground">
              {graph.summary.held_count}
            </span>
            <span className="text-xs text-ink-secondary">actively executing builders</span>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="flex flex-col gap-1 px-4 py-3.5">
            <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
              Waiting Declarations
            </span>
            <span
              className={cn(
                "mono text-2xl font-semibold",
                graph.summary.waiting_count > 0 ? "text-warning" : "text-foreground",
              )}
            >
              {graph.summary.waiting_count}
            </span>
            <span className="text-xs text-ink-secondary">serialized in waiting_lock</span>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="flex flex-col gap-1 px-4 py-3.5">
            <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
              Blocking Edges
            </span>
            <span
              className={cn(
                "mono text-2xl font-semibold",
                graph.summary.blocking_edge_count > 0 ? "text-destructive" : "text-foreground",
              )}
            >
              {graph.summary.blocking_edge_count}
            </span>
            <span className="text-xs text-ink-secondary">active ticket-to-ticket conflicts</span>
          </CardContent>
        </Card>
      </section>

      <Card>
        <CardHeader>
          <CardTitle id="lock-graph-heading">
            <Lock />
            Contention Topology
          </CardTitle>
          <CardDescription>
            Click or press Enter on any scope to highlight · Select a ticket to inspect
          </CardDescription>
        </CardHeader>
        <CardContent>
          {graph.locks.length === 0 ? (
            <Empty>
              <Lock aria-hidden="true" />
              <EmptyTitle>Zero Active Locks</EmptyTitle>
              <EmptyDescription>No tickets currently hold or wait on delta_locks.</EmptyDescription>
            </Empty>
          ) : (
            <LockContentionSvg graph={graph} onSelectTicket={(id) => navigate(`/tickets/${id}`)} />
          )}
        </CardContent>
      </Card>

      <div className="flex flex-col gap-4">
        <Card>
          <CardHeader>
            <CardTitle id="hot-entities-heading">
              <Flame />
              Hot Contention Entities
            </CardTitle>
            <CardDescription>Sorted by waiting tickets</CardDescription>
          </CardHeader>
          <TableContainer>
            {graph.hot_entities.length === 0 ? (
              <Empty>
                <EmptyDescription>No contested scopes.</EmptyDescription>
              </Empty>
            ) : (
              <Table>
                <TableHeader>
                  <TableRow className="hover:bg-transparent">
                    <TableHead>Scope Key</TableHead>
                    <TableHead>Kind</TableHead>
                    <TableHead>Held</TableHead>
                    <TableHead>Waiting</TableHead>
                    <TableHead>Tickets</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {graph.hot_entities.map((ent, idx) => (
                    <TableRow key={`${ent.repo_id ?? 0}-${ent.scope_kind}-${ent.scope_key}-${idx}`}>
                      <TableCell className="mono font-semibold">{ent.scope_key}</TableCell>
                      <TableCell className="mono">{ent.scope_kind}</TableCell>
                      <TableCell className="mono">{ent.held_count}</TableCell>
                      <TableCell
                        className={cn("mono", ent.waiting_count > 0 && "text-warning")}
                      >
                        {ent.waiting_count}
                      </TableCell>
                      <TableCell>
                        <div className="flex flex-wrap gap-1.5">
                          {ent.ticket_ids.map((tid) => (
                            <Link
                              key={tid}
                              to={`/tickets/${tid}`}
                              className={cn(
                                badgeVariants({ variant: "neutral" }),
                                "min-h-6 no-underline hover:underline",
                              )}
                            >
                              #{tid}
                            </Link>
                          ))}
                        </div>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </TableContainer>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle id="lock-ledger-heading">
              Active Lock Ledger &amp; Release Override
            </CardTitle>
          </CardHeader>
          <TableContainer>
            {graph.locks.length === 0 ? (
              <Empty>
                <EmptyDescription>Lock ledger is clean.</EmptyDescription>
              </Empty>
            ) : (
              <Table>
                <TableHeader>
                  <TableRow className="hover:bg-transparent">
                    <TableHead>Ticket</TableHead>
                    <TableHead>Scope</TableHead>
                    <TableHead>State</TableHead>
                    <TableHead>Age</TableHead>
                    <TableHead className="text-right">Override</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {graph.locks.map((lk, idx) => (
                    <LockLedgerRow
                      key={`${lk.ticket_id}-${lk.scope_key}-${idx}`}
                      lk={lk}
                      idx={idx}
                      serverNowMs={serverNowMs}
                      onFeedback={setFeedback}
                    />
                  ))}
                </TableBody>
              </Table>
            )}
          </TableContainer>
        </Card>
      </div>
    </>
  );
}
