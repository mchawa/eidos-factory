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
import { useState } from "react";
import {
  Form,
  isRouteErrorResponse,
  Link,
  useActionData,
  useNavigation,
  useOutletContext,
  useRouteError,
  useSubmit,
} from "react-router";

import type { ConsoleOutletContext } from "./console-layout";
import type { Route } from "./+types/ticket-detail";
import { ConfirmActionButton } from "~/components/ConfirmActionButton";
import { ConsoleErrorPanel } from "~/components/ConsoleErrorPanel";
import { StatusBadge } from "~/components/StatusBadge";
import { Alert, AlertDescription } from "~/components/ui/alert";
import { Badge, badgeVariants } from "~/components/ui/badge";
import { Button } from "~/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "~/components/ui/card";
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
import { cn } from "~/lib/utils";
import { parseIntStrict } from "~/lib/validation";

export const meta: Route.MetaFunction = ({ loaderData }) => [
  {
    title: loaderData?.detail
      ? `Ticket #${loaderData.detail.ticket.id} — Eidos Factory Console`
      : "Ticket Inspector",
  },
  {
    name: "description",
    content: "Detailed ticket lifecycle inspector, worker runs, delta locks, and operator recovery controls.",
  },
];

export async function loader({ request, params }: Route.LoaderArgs) {
  const session = await requireOperatorSession(request);
  const ticketId = parseIntStrict(params.ticketId, { min: 1 });
  if (ticketId === null) {
    throw new Response("Invalid ticket ID", { status: 400 });
  }
  const client = createConsoleApiClient({ actor: session.actor });
  try {
    const detail = await client.getTicketDetail(ticketId);
    return { detail, serverNowMs: Date.now() };
  } catch (err) {
    if (err instanceof ConsoleApiError && err.status === 404) {
      throw new Response(`Ticket #${ticketId} not found`, { status: 404 });
    }
    throw err;
  }
}

export async function action({ request, params }: Route.ActionArgs) {
  const session = await requireOperatorSession(request);
  const ticketId = parseIntStrict(params.ticketId, { min: 1 });
  if (ticketId === null) {
    return Response.json({ error: "Invalid ticket ID." }, { status: 400 });
  }
  const formData = await request.formData();
  const intent = String(formData.get("intent") || "");
  const client = createConsoleApiClient({ actor: session.actor });

  try {
    if (intent === "approve_spec") {
      const contractHash = String(formData.get("contract_hash") || "").trim();
      await client.approveSpec(ticketId, { contract_hash: contractHash, post_forge_status: true });
      return {
        ok: true,
        message: `Spec approved for ticket #${ticketId} and Temporal workflow signaled.`,
      };
    }
    if (intent === "cancel_ticket") {
      const reason = String(formData.get("reason") || "Cancelled from Ticket Inspector").trim();
      const res = await client.cancelTicket(ticketId, reason);
      return {
        ok: true,
        message: `Cancelled ticket #${ticketId} and released ${res.released_locks} lock(s).`,
      };
    }
    if (intent === "retry_ticket") {
      const provider = String(formData.get("provider") || "").trim() || undefined;
      const model = String(formData.get("model") || "").trim() || undefined;
      const res = await client.retryTicket(ticketId, { provider, model });
      return { ok: true, message: `Retried ticket #${ticketId} on workflow ${res.workflow_id}.` };
    }
    if (intent === "release_locks") {
      const reason = String(
        formData.get("reason") || "Manual operator lock override",
      ).trim();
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
    return Response.json(
      { error: message },
      { status: err instanceof ConsoleApiError ? err.status : 500 },
    );
  }
}

export default function TicketDetailPage({ loaderData }: Route.ComponentProps) {
  const { detail, serverNowMs } = loaderData;
  const { config } = useOutletContext<ConsoleOutletContext>();
  const { ticket, worker_runs, locks, children, audit_events } = detail;
  const actionData = useActionData<{ ok?: boolean; message?: string; error?: string }>();
  const navigation = useNavigation();
  const submit = useSubmit();
  const [cancelReason, setCancelReason] = useState("");

  const activeIntent =
    navigation.state !== "idle" && navigation.formData
      ? String(navigation.formData.get("intent") || "")
      : "";

  const stageIndex = TICKET_PIPELINE_STAGES.indexOf(ticket.state);
  const activeLocksCount = locks.filter((l) => l.lock_state !== "released").length;
  const retryable =
    ticket.state === "failed" || ticket.state === "blocked" || ticket.state === "cancelled";
  const cancellable = ticket.state !== "merged" && ticket.state !== "cancelled";
  const providers = config ? Object.keys(config.x_eidos.providers) : ["anthropic", "openai", "google"];

  return (
    <>
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <div className="mb-1.5 flex flex-wrap items-center gap-2">
            <Button asChild variant="ghost" size="sm" className="pl-0">
              <Link to="/tickets">
                <ArrowLeft data-icon="inline-start" />
                Tickets
              </Link>
            </Button>
            <span className="mono text-muted-foreground">#{ticket.id}</span>
            <StatusBadge value={ticket.state} />
            <Badge variant="neutral">{ticket.mode}</Badge>
            {ticket.dlt_id && <Badge variant="info">{ticket.dlt_id}</Badge>}
            {ticket.exp_id && <Badge variant="info">{ticket.exp_id}</Badge>}
          </div>
          <h1 className="m-0 text-[21px] font-semibold tracking-[-0.02em] text-foreground">
            {ticket.title}
          </h1>
          <p className="mono m-0 mt-1 text-[12.5px] text-ink-secondary">
            {ticket.repo_slug} · branch {ticket.branch_name || "pending"} · priority P
            {ticket.priority} · attempts {ticket.attempts}/{ticket.max_attempts}
          </p>
        </div>

        {ticket.pr_url && (
          <Button asChild size="sm">
            <a href={ticket.pr_url} target="_blank" rel="noreferrer">
              Open PR #{ticket.pr_number}
              <ExternalLink data-icon="inline-end" />
            </a>
          </Button>
        )}
      </div>

      {actionData?.message && (
        <Alert variant="success" role="status" id="ticket-detail-feedback">
          <CheckCircle2 />
          <AlertDescription>{actionData.message}</AlertDescription>
        </Alert>
      )}
      {actionData?.error && (
        <Alert variant="danger" role="alert">
          <AlertDescription>{actionData.error}</AlertDescription>
        </Alert>
      )}

      {/* Stage Stepper */}
      <Card>
        <CardContent className="px-4 py-3">
          <div className="flex flex-wrap items-center gap-1.5" aria-label="Workflow lifecycle progression">
            {TICKET_PIPELINE_STAGES.map((stage, idx) => {
              const isDone = stageIndex !== -1 && idx < stageIndex;
              const isCurrent = stageIndex !== -1 && idx === stageIndex;
              return (
                <span
                  key={stage}
                  aria-current={isCurrent ? "step" : undefined}
                  className={cn(
                    "mono inline-flex items-center gap-1.5 whitespace-nowrap rounded-sm border px-2 py-1 text-[11px]",
                    isDone
                      ? "border-success bg-success-bg text-success"
                      : isCurrent
                        ? "border-primary bg-primary-tint font-semibold text-primary"
                        : "border-border bg-secondary text-muted-foreground",
                  )}
                >
                  {idx + 1}. {humanizeState(stage)}
                </span>
              );
            })}
          </div>
        </CardContent>
      </Card>

      {/* Operator Controls + Metadata */}
      <div className="grid grid-cols-1 items-start gap-4 min-[1025px]:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)]">
        <Card>
          <CardHeader>
            <CardTitle id="ticket-controls-heading">Operator Lifecycle Controls</CardTitle>
            <CardDescription>All mutations logged in audit_events</CardDescription>
          </CardHeader>
          <CardContent className="flex flex-col gap-3.5">
            {ticket.state === "awaiting_spec_approval" && ticket.approved_contract_hash && (
              <Alert variant="warning" className="flex-wrap">
                <div className="min-w-0">
                  <strong>Draft SpecDelta awaiting approval</strong>
                  <div className="mono mt-0.5 break-all text-[11.5px]">
                    SHA-256: {ticket.approved_contract_hash}
                  </div>
                </div>
                <Form method="post">
                  <input type="hidden" name="intent" value="approve_spec" />
                  <input type="hidden" name="contract_hash" value={ticket.approved_contract_hash} />
                  <Button
                    id="detail-approve-spec-btn"
                    type="submit"
                    variant="success"
                    size="sm"
                    disabled={activeIntent === "approve_spec"}
                  >
                    <ShieldCheck data-icon="inline-start" />
                    {activeIntent === "approve_spec" ? "Approving…" : "Approve Spec"}
                  </Button>
                </Form>
              </Alert>
            )}

            <div className="flex flex-wrap items-center gap-2">
              {cancellable && (
                <div className="flex flex-wrap items-center gap-1.5">
                  <Field className="w-[210px]">
                    <FieldLabel htmlFor="detail-cancel-reason" className="sr-only">
                      Cancellation reason
                    </FieldLabel>
                    <Input
                      id="detail-cancel-reason"
                      name="reason"
                      type="text"
                      className="h-8 text-[13px]"
                      autoComplete="off"
                      placeholder="Cancellation reason…"
                      value={cancelReason}
                      onChange={(e) => setCancelReason(e.target.value)}
                    />
                  </Field>
                  <ConfirmActionButton
                    id="detail-cancel-btn"
                    triggerIcon={<XCircle data-icon="inline-start" />}
                    triggerLabel={activeIntent === "cancel_ticket" ? "Cancelling…" : "Cancel Ticket"}
                    variant="destructive"
                    size="sm"
                    disabled={activeIntent === "cancel_ticket"}
                    dialogTitle={`Cancel ticket #${ticket.id}?`}
                    dialogDescription="This cancels the running workflow and releases all active locks owned by this ticket."
                    confirmLabel="Cancel Ticket"
                    onConfirm={() => {
                      submit(
                        {
                          intent: "cancel_ticket",
                          reason: cancelReason.trim() || "Cancelled from Ticket Inspector",
                        },
                        { method: "post" },
                      );
                    }}
                  />
                </div>
              )}

              {activeLocksCount > 0 && (
                <ConfirmActionButton
                  id="detail-release-locks-btn"
                  triggerIcon={<Unlock data-icon="inline-start" />}
                  triggerLabel={
                    activeIntent === "release_locks"
                      ? "Releasing…"
                      : `Force Release ${activeLocksCount} Lock(s)`
                  }
                  variant="outline"
                  size="sm"
                  disabled={activeIntent === "release_locks"}
                  dialogTitle={`Force release ${activeLocksCount} lock(s) on ticket #${ticket.id}?`}
                  dialogDescription="Unblocking waiting tickets while this branch is still active can cause concurrent edit conflicts."
                  confirmLabel="Force Release Locks"
                  onConfirm={() => {
                    submit(
                      {
                        intent: "release_locks",
                        reason: "Operator manual lock release from Ticket Inspector",
                      },
                      { method: "post" },
                    );
                  }}
                />
              )}
            </div>

            {retryable && (
              <Form
                key={`retry-${ticket.id}-${worker_runs[0]?.id ?? 0}`}
                method="post"
                className="flex flex-wrap items-center gap-2 rounded-sm bg-secondary p-2.5"
              >
                <input type="hidden" name="intent" value="retry_ticket" />
                <Field className="w-auto">
                  <FieldLabel htmlFor="detail-retry-provider" className="sr-only">
                    Retry provider
                  </FieldLabel>
                  <NativeSelect
                    id="detail-retry-provider"
                    name="provider"
                    className="h-8 w-auto text-[13px]"
                    defaultValue={providers[0] || "anthropic"}
                  >
                    {providers.map((p) => (
                      <option key={p} value={p}>
                        {p}
                      </option>
                    ))}
                  </NativeSelect>
                </Field>
                <Field className="w-[200px]">
                  <FieldLabel htmlFor="detail-retry-model" className="sr-only">
                    Retry model identifier
                  </FieldLabel>
                  <Input
                    id="detail-retry-model"
                    name="model"
                    type="text"
                    className="h-8 font-mono text-xs"
                    spellCheck={false}
                    autoComplete="off"
                    defaultValue={worker_runs[0]?.model || "claude-sonnet-4-6"}
                  />
                </Field>
                <Button
                  id="detail-retry-btn"
                  type="submit"
                  variant="default"
                  size="sm"
                  disabled={activeIntent === "retry_ticket"}
                >
                  <RotateCcw data-icon="inline-start" />
                  {activeIntent === "retry_ticket" ? "Retrying…" : "Retry Ticket"}
                </Button>
              </Form>
            )}

            <Form
              key={`flags-${ticket.id}-${ticket.missed_conflict}-${ticket.reverted}-${ticket.state}`}
              method="post"
              className="flex flex-wrap items-center justify-between gap-3 border-t border-border pt-2.5"
            >
              <input type="hidden" name="intent" value="update_flags" />
              {ticket.state === "merged" && <input type="hidden" name="allow_reverted" value="1" />}
              <div className="flex flex-wrap gap-3.5">
                <label className="inline-flex min-h-6 cursor-pointer items-center gap-1.5 text-[13px]">
                  <input
                    id="flag-missed-conflict"
                    type="checkbox"
                    name="missed_conflict"
                    defaultChecked={ticket.missed_conflict}
                  />
                  Missed conflict (blast-radius gap)
                </label>
                <label
                  className={cn(
                    "inline-flex min-h-6 items-center gap-1.5 text-[13px]",
                    ticket.state === "merged" ? "cursor-pointer" : "opacity-55",
                  )}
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
              <Button
                id="detail-save-flags-btn"
                type="submit"
                size="sm"
                disabled={activeIntent === "update_flags"}
              >
                <Flag data-icon="inline-start" />
                {activeIntent === "update_flags" ? "Saving…" : "Save Metric Flags"}
              </Button>
            </Form>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle id="ticket-meta-heading">Contract &amp; Governance Metadata</CardTitle>
          </CardHeader>
          <CardContent className="flex flex-col gap-2.5 text-[13px]">
            <div>
              <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
                Approved Contract Hash
              </span>
              <div className="mono mt-0.5 break-all">{ticket.approved_contract_hash || "—"}</div>
            </div>
            <div className="grid grid-cols-2 gap-2.5">
              <div>
                <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
                  Approved By
                </span>
                <div className="mono">{ticket.approved_by || "—"}</div>
              </div>
              <div>
                <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
                  Base Commit SHA
                </span>
                <div className="mono">{shortHash(ticket.base_commit_sha, 12)}</div>
              </div>
            </div>
            {ticket.parent_ticket_id && (
              <div>
                <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
                  Parent Exploration / Ticket
                </span>
                <div>
                  <Link
                    to={`/tickets/${ticket.parent_ticket_id}`}
                    className="mono inline-flex min-h-6 items-center hover:underline"
                  >
                    #{ticket.parent_ticket_id}
                  </Link>
                </div>
              </div>
            )}
            {children.length > 0 && (
              <div>
                <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
                  Spawned Child Tickets
                </span>
                <div className="mt-1 flex flex-wrap gap-1.5">
                  {children.map((c) => (
                    <Link
                      key={c.id}
                      to={`/tickets/${c.id}`}
                      className={cn(
                        badgeVariants({ variant: "info" }),
                        "min-h-6 no-underline hover:underline",
                      )}
                    >
                      #{c.id} {c.dlt_id || c.title.slice(0, 24)}
                    </Link>
                  ))}
                </div>
              </div>
            )}
            {ticket.body && (
              <div>
                <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
                  Task Brief
                </span>
                <pre className="m-0 mt-1 overflow-x-auto rounded-sm border border-border bg-secondary p-3 font-mono text-xs break-words whitespace-pre-wrap">
                  {ticket.body}
                </pre>
              </div>
            )}
          </CardContent>
        </Card>
      </div>

      {/* Worker Runs */}
      <Card>
        <CardHeader>
          <CardTitle id="worker-runs-heading">
            <Terminal />
            Sandboxed Worker Runs ({worker_runs.length})
          </CardTitle>
        </CardHeader>
        <TableContainer>
          {worker_runs.length === 0 ? (
            <Empty>
              <EmptyDescription>No sandboxed harness executions recorded yet.</EmptyDescription>
            </Empty>
          ) : (
            <Table>
              <TableHeader>
                <TableRow className="hover:bg-transparent">
                  <TableHead>Run</TableHead>
                  <TableHead>Stage</TableHead>
                  <TableHead>Provider / Model</TableHead>
                  <TableHead>Harness / Sandbox</TableHead>
                  <TableHead>Exit</TableHead>
                  <TableHead>Tokens</TableHead>
                  <TableHead>Duration</TableHead>
                  <TableHead>Patch SHA</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {worker_runs.map((run) => (
                  <TableRow key={run.id}>
                    <TableCell className="mono">#{run.id}</TableCell>
                    <TableCell>
                      <Badge variant="info">{run.stage}</Badge>
                    </TableCell>
                    <TableCell className="mono">
                      {run.provider} / {run.model}
                    </TableCell>
                    <TableCell className="mono">
                      {run.harness}
                      {run.sandbox_name ? ` · ${run.sandbox_name}` : ""}
                    </TableCell>
                    <TableCell>
                      {run.exit_code === null ? (
                        <StatusBadge value="building" label="running" />
                      ) : (
                        <StatusBadge
                          value={run.exit_code === 0 ? "merged" : "failed"}
                          label={`exit ${run.exit_code}`}
                        />
                      )}
                    </TableCell>
                    <TableCell className="mono">{formatCompactTokens(run.total_tokens)}</TableCell>
                    <TableCell className="mono">{formatDuration(run.duration_seconds)}</TableCell>
                    <TableCell className="mono">{shortHash(run.patch_sha256, 10)}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </TableContainer>
      </Card>

      {/* Locks & Scoped Audit */}
      <div className="flex flex-col gap-4">
        <Card>
          <CardHeader>
            <CardTitle id="ticket-locks-heading">
              <Lock />
              Delta Locks ({locks.length})
            </CardTitle>
          </CardHeader>
          <TableContainer>
            {locks.length === 0 ? (
              <Empty>
                <EmptyDescription>No delta_locks entries for this ticket.</EmptyDescription>
              </Empty>
            ) : (
              <Table>
                <TableHeader>
                  <TableRow className="hover:bg-transparent">
                    <TableHead>Scope Key</TableHead>
                    <TableHead>Kind</TableHead>
                    <TableHead>Op</TableHead>
                    <TableHead>State</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {locks.map((lk, idx) => (
                    <TableRow key={`${lk.scope_kind}-${lk.scope_key}-${idx}`}>
                      <TableCell className="mono">{lk.scope_key}</TableCell>
                      <TableCell className="mono">{lk.scope_kind}</TableCell>
                      <TableCell className="mono">{lk.operation}</TableCell>
                      <TableCell>
                        <StatusBadge
                          value={
                            lk.lock_state === "held"
                              ? "building"
                              : lk.lock_state === "declared"
                                ? "waiting_lock"
                                : "merged"
                          }
                          label={lk.lock_state}
                        />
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
            <CardTitle id="ticket-audit-heading">
              Scoped Audit Events ({audit_events.length})
            </CardTitle>
          </CardHeader>
          <TableContainer>
            {audit_events.length === 0 ? (
              <Empty>
                <EmptyDescription>No audit events recorded for this ticket.</EmptyDescription>
              </Empty>
            ) : (
              <Table>
                <TableHeader>
                  <TableRow className="hover:bg-transparent">
                    <TableHead>Event</TableHead>
                    <TableHead>Actor</TableHead>
                    <TableHead>When</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {audit_events.map((ev, idx) => (
                    <TableRow key={ev.id ?? `${ev.event_type}-${idx}`}>
                      <TableCell className="mono">{ev.event_type}</TableCell>
                      <TableCell className="mono">{ev.actor}</TableCell>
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
      </div>
    </>
  );
}

export function ErrorBoundary() {
  const error = useRouteError();
  let heading = "Ticket Inspector Error";
  let details = "An unexpected error occurred while loading this ticket.";
  if (isRouteErrorResponse(error)) {
    heading = error.status === 404 ? "404 — Ticket Not Found" : `HTTP ${error.status}`;
    details =
      typeof error.data === "string" && error.data.trim()
        ? error.data
        : error.statusText || details;
  } else if (error instanceof Error) {
    details = error.message;
  }
  return <ConsoleErrorPanel heading={heading} details={details} />;
}
