import { CheckCircle2, Plus, RotateCcw, Search, XCircle } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Form, Link, useFetcher, useOutletContext, useSubmit } from "react-router";

import type { ConsoleOutletContext } from "./console-layout";
import type { Route } from "./+types/tickets";
import { ConfirmActionButton } from "~/components/ConfirmActionButton";
import { StatusBadge } from "~/components/StatusBadge";
import { Alert, AlertDescription } from "~/components/ui/alert";
import { Badge } from "~/components/ui/badge";
import { Button } from "~/components/ui/button";
import { Card, CardHeader } from "~/components/ui/card";
import { Empty, EmptyActions, EmptyTitle } from "~/components/ui/empty";
import { Field, FieldLabel } from "~/components/ui/field";
import { Input } from "~/components/ui/input";
import { NativeSelect } from "~/components/ui/native-select";
import { ConsoleApiError, createConsoleApiClient } from "~/lib/api.server";
import {
  formatRelativeAge,
  humanizeState,
  TERMINAL_ERROR_STATES,
  TICKET_PIPELINE_STAGES,
} from "~/lib/format";
import { requireOperatorSession } from "~/lib/session.server";
import type { TicketItem, TicketMode } from "~/lib/types";
import { parseIntStrict } from "~/lib/validation";

const VIEWPORT_HEIGHT = 560;
const OVERSCAN = 8;
const ALL_STATES = [...TICKET_PIPELINE_STAGES, ...TERMINAL_ERROR_STATES];

export const meta: Route.MetaFunction = () => [
  { title: "Tickets Queue — Eidos Factory Console" },
  {
    name: "description",
    content: "Virtualized high-concurrency ticket queue with filtering, search, and lifecycle actions.",
  },
];

export async function loader({ request }: Route.LoaderArgs) {
  const session = await requireOperatorSession(request);
  const url = new URL(request.url);
  const state = url.searchParams.get("state") || "";
  const mode = url.searchParams.get("mode") || "";
  const q = url.searchParams.get("q") || "";
  const rawRepo = url.searchParams.get("repo_id");
  const repoId = rawRepo && /^\d+$/.test(rawRepo) ? Number(rawRepo) : null;

  const client = createConsoleApiClient({ actor: session.actor });
  const result = await client.listTickets({
    repoId,
    state: state || undefined,
    mode: mode || undefined,
    q: q || undefined,
    limit: 1000,
    offset: 0,
  });

  return {
    items: result.items,
    total: result.total,
    filters: { state, mode, q, repoId: rawRepo || "" },
    serverNowMs: Date.now(),
  };
}

export async function action({ request }: Route.ActionArgs) {
  const session = await requireOperatorSession(request);
  const formData = await request.formData();
  const intent = String(formData.get("intent") || "");
  const client = createConsoleApiClient({ actor: session.actor });

  try {
    if (intent === "create_ticket") {
      const repoId = parseIntStrict(formData.get("repo_id"), {
        min: 1,
        max: 1_000_000,
        defaultValue: 1,
      });
      const priority = parseIntStrict(formData.get("priority"), {
        min: 1,
        max: 1000,
        defaultValue: 100,
      });
      if (repoId === null) {
        return Response.json({ error: "repo_id must be a positive integer." }, { status: 400 });
      }
      if (priority === null) {
        return Response.json(
          { error: "priority must be an integer between 1 and 1000." },
          { status: 400 },
        );
      }
      const title = String(formData.get("title") || "").trim();
      if (!title) {
        return Response.json({ error: "Ticket title is required." }, { status: 400 });
      }
      const body = String(formData.get("body") || "");
      const mode = String(formData.get("mode") || "planned") as TicketMode;
      const routingMode = String(formData.get("routing_mode") || "auto");
      const rawProvider = String(formData.get("provider") || "").trim();
      const rawModel = String(formData.get("model") || "").trim();
      if (routingMode === "manual" && (!rawProvider || !rawModel)) {
        return Response.json(
          { error: "Manual routing requires both a provider and a model identifier." },
          { status: 400 },
        );
      }
      const provider = routingMode === "manual" ? rawProvider : undefined;
      const model = routingMode === "manual" ? rawModel : undefined;
      const domainTag = String(formData.get("domain_tag") || "").trim() || null;
      const labels = String(formData.get("labels") || "")
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      const agentOverrides: Record<string, number> = {};
      for (const st of ["triage", "research", "plan", "build", "review"] as const) {
        const rawOv = String(formData.get(`override_${st}`) || "").trim();
        if (!rawOv) continue;
        const parsedOv = parseIntStrict(rawOv, { min: 1, max: 1_000_000_000 });
        if (parsedOv === null) {
          return Response.json(
            { error: `Invalid agent override for stage '${st}'.` },
            { status: 400 },
          );
        }
        agentOverrides[st] = parsedOv;
      }
      const rawPaths = String(formData.get("file_paths") || "");
      const filePaths = rawPaths
        .split(/\r?\n|,/)
        .map((p) => p.trim())
        .filter(Boolean);

      const res = await client.submitTicket({
        repo_id: repoId,
        title,
        body,
        mode,
        provider,
        model,
        priority,
        file_paths: filePaths,
        domain_tag: domainTag,
        labels,
        agent_overrides: Object.keys(agentOverrides).length > 0 ? agentOverrides : undefined,
      });
      return {
        ok: true,
        ticket_id: res.ticket.id,
        workflow_id: res.workflow_id,
        message: `Dispatched ticket #${res.ticket.id} (${res.workflow_id}).`,
      };
    }

    const ticketId = parseIntStrict(formData.get("ticket_id"), { min: 1 });
    if (ticketId === null) {
      return Response.json({ error: "Invalid ticket ID." }, { status: 400 });
    }

    if (intent === "cancel_ticket") {
      const res = await client.cancelTicket(ticketId, "Cancelled from Tickets Queue");
      return {
        ok: true,
        message: `Cancelled ticket #${ticketId} (released ${res.released_locks} lock(s)).`,
      };
    }

    if (intent === "retry_ticket") {
      const res = await client.retryTicket(ticketId);
      return { ok: true, message: `Retried ticket #${ticketId} → ${res.workflow_id}.` };
    }

    return Response.json({ error: `Unsupported action: ${intent}` }, { status: 400 });
  } catch (err) {
    const message = err instanceof ConsoleApiError ? err.message : "Ticket operation failed.";
    return Response.json(
      { error: message },
      { status: err instanceof ConsoleApiError ? err.status : 500 },
    );
  }
}

export function computeVirtualWindow(
  totalItems: number,
  scrollTop: number,
  rowHeight: number,
  viewportHeight = VIEWPORT_HEIGHT,
  overscan = OVERSCAN,
) {
  const totalHeight = totalItems * rowHeight;
  const maxScrollTop = Math.max(0, totalHeight - viewportHeight);
  const clampedScrollTop = Math.min(Math.max(0, scrollTop), maxScrollTop);
  const startIndex = Math.max(0, Math.floor(clampedScrollTop / rowHeight) - overscan);
  const visibleCount = Math.ceil(viewportHeight / rowHeight) + overscan * 2;
  const endIndex = Math.min(totalItems, startIndex + visibleCount);
  return { startIndex, endIndex, totalHeight };
}

function TicketQueueRow({
  ticket,
  rowIndex,
  rowHeight,
  serverNowMs,
  onFeedback,
}: {
  ticket: TicketItem;
  rowIndex: number;
  rowHeight: number;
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

  const retryable =
    ticket.state === "failed" || ticket.state === "blocked" || ticket.state === "cancelled";
  const cancellable = ticket.state !== "merged" && ticket.state !== "cancelled";

  return (
    <div
      role="row"
      aria-rowindex={rowIndex}
      className="console-queue-grid grid items-center gap-2 border-b border-border px-3 text-[13px] transition-colors hover:bg-accent"
      style={{ height: `${rowHeight}px` }}
    >
      <div role="cell" className="min-w-0">
        <Link to={`/tickets/${ticket.id}`} className="mono font-semibold hover:underline">
          #{ticket.id}
        </Link>
      </div>
      <div role="cell" className="min-w-0">
        <Link
          to={`/tickets/${ticket.id}`}
          className="block truncate font-medium text-foreground no-underline hover:underline"
          title={ticket.title}
        >
          {ticket.title}
        </Link>
        <div className="mono truncate text-[11px] text-muted-foreground">
          {ticket.dlt_id || ticket.exp_id || ticket.repo_slug}
          {ticket.pr_number ? ` · PR #${ticket.pr_number}` : ""}
        </div>
      </div>
      <div role="cell" className="min-w-0">
        <Badge variant="neutral">{ticket.mode}</Badge>
      </div>
      <div role="cell" className="min-w-0">
        <StatusBadge value={ticket.state} />
      </div>
      <div role="cell" className="mono hidden min-w-0 text-xs text-ink-secondary min-[821px]:block">
        P{ticket.priority} · {ticket.attempts}/{ticket.max_attempts}
      </div>
      <div role="cell" className="mono hidden min-w-0 text-[11.5px] text-muted-foreground min-[821px]:block">
        {formatRelativeAge(ticket.updated_at, serverNowMs)}
      </div>
      <div
        role="cell"
        className="hidden items-center justify-end gap-1 min-[821px]:flex"
      >
        {retryable && (
          <fetcher.Form method="post">
            <input type="hidden" name="intent" value="retry_ticket" />
            <input type="hidden" name="ticket_id" value={ticket.id} />
            <Button
              id={`retry-ticket-${ticket.id}`}
              type="submit"
              size="sm"
              disabled={busy}
              aria-label={`Retry ticket #${ticket.id}`}
              title={`Retry ticket #${ticket.id}`}
            >
              <RotateCcw data-icon="inline-start" />
              Retry
            </Button>
          </fetcher.Form>
        )}
        {cancellable && (
          <ConfirmActionButton
            id={`cancel-ticket-${ticket.id}`}
            triggerIcon={<XCircle />}
            triggerAriaLabel={`Cancel ticket #${ticket.id}`}
            triggerTitle="Cancel ticket and release locks"
            variant="destructive"
            size="icon-sm"
            disabled={busy}
            dialogTitle={`Cancel ticket #${ticket.id}?`}
            dialogDescription="This cancels the ticket workflow and releases all active delta locks held or declared by this ticket."
            confirmLabel="Cancel Ticket"
            onConfirm={() => {
              fetcher.submit(
                { intent: "cancel_ticket", ticket_id: String(ticket.id) },
                { method: "post" },
              );
            }}
          />
        )}
      </div>
    </div>
  );
}

export default function TicketsQueuePage({ loaderData }: Route.ComponentProps) {
  const { items, total, filters, serverNowMs } = loaderData;
  const submit = useSubmit();
  const { overview, density, openSubmitDrawer } = useOutletContext<ConsoleOutletContext>();

  const rowHeight = density === "compact" ? 42 : 50;
  const rafRef = useRef<number | null>(null);
  const latestScrollTopRef = useRef(0);
  const scrollContainerRef = useRef<HTMLDivElement | null>(null);
  const searchInputRef = useRef<HTMLInputElement | null>(null);
  const [scrollTop, setScrollTop] = useState(0);
  const [feedback, setFeedback] = useState<{ ok?: boolean; text: string } | null>(null);

  useEffect(() => {
    return () => {
      if (rafRef.current !== null) cancelAnimationFrame(rafRef.current);
    };
  }, []);

  // Reset scroll offset only when filters change; on live SSE updates clamp without jumping to top.
  useEffect(() => {
    latestScrollTopRef.current = 0;
    setScrollTop(0);
    if (scrollContainerRef.current) {
      scrollContainerRef.current.scrollTop = 0;
    }
  }, [filters.q, filters.state, filters.mode, filters.repoId]);

  useEffect(() => {
    const maxScrollTop = Math.max(0, items.length * rowHeight - VIEWPORT_HEIGHT);
    if (latestScrollTopRef.current > maxScrollTop) {
      latestScrollTopRef.current = maxScrollTop;
      setScrollTop(maxScrollTop);
      if (scrollContainerRef.current) {
        scrollContainerRef.current.scrollTop = maxScrollTop;
      }
    }
  }, [items.length, rowHeight]);

  // Keep search input synchronized with URL resets without remounting and dropping focus.
  useEffect(() => {
    if (
      searchInputRef.current &&
      document.activeElement !== searchInputRef.current &&
      searchInputRef.current.value !== filters.q
    ) {
      searchInputRef.current.value = filters.q;
    }
  }, [filters.q]);

  const { startIndex, endIndex, totalHeight } = computeVirtualWindow(
    items.length,
    scrollTop,
    rowHeight,
  );
  const visibleRows = items.slice(startIndex, endIndex);
  const repos = overview?.repos ?? [];

  const handleScroll = (nextTop: number) => {
    latestScrollTopRef.current = nextTop;
    if (rafRef.current !== null) return;
    rafRef.current = requestAnimationFrame(() => {
      rafRef.current = null;
      setScrollTop(latestScrollTopRef.current);
    });
  };

  return (
    <>
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="m-0 text-[21px] font-semibold tracking-[-0.02em] text-foreground">
            Tickets Work Queue
          </h1>
          <p className="m-0 mt-1 text-[13px] text-ink-secondary">
            Virtualized queue across <span className="mono">{total}</span> matching ticket(s) ·
            Planned, Direct, and Exploration tracks.
          </p>
        </div>
        <Button
          id="queue-new-ticket-btn"
          type="button"
          variant="default"
          size="sm"
          onClick={openSubmitDrawer}
          disabled={overview?.circuit_breaker.state === "open"}
        >
          <Plus data-icon="inline-start" />
          Dispatch Ticket
        </Button>
      </div>

      {feedback && (
        <Alert variant={feedback.ok ? "success" : "danger"} role={feedback.ok ? "status" : "alert"} id="tickets-feedback">
          {feedback.ok && <CheckCircle2 />}
          <AlertDescription>{feedback.text}</AlertDescription>
        </Alert>
      )}

      <Card>
        <CardHeader className="px-4 py-3">
          <Form method="get" className="flex w-full flex-wrap items-center gap-2">
            <Field className="relative min-w-[220px] max-w-[340px] flex-1">
              <FieldLabel htmlFor="ticket-search-input" className="sr-only">
                Search tickets
              </FieldLabel>
              <Search
                aria-hidden="true"
                className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground"
              />
              <Input
                ref={searchInputRef}
                id="ticket-search-input"
                name="q"
                type="search"
                className="h-8 pl-8 text-[13px]"
                placeholder="Search title, #ID, DLT-*, branch…"
                spellCheck={false}
                autoComplete="off"
                defaultValue={filters.q}
              />
            </Field>

            <Field className="w-auto">
              <FieldLabel htmlFor="ticket-state-filter" className="sr-only">
                Filter by state
              </FieldLabel>
              <NativeSelect
                key={`state-${filters.state}`}
                id="ticket-state-filter"
                name="state"
                className="h-8 w-auto min-w-[140px] text-[13px]"
                defaultValue={filters.state}
                onChange={(e) => submit(e.currentTarget.form)}
              >
                <option value="">All states</option>
                {ALL_STATES.map((st) => (
                  <option key={st} value={st}>
                    {humanizeState(st)}
                  </option>
                ))}
              </NativeSelect>
            </Field>

            <Field className="w-auto">
              <FieldLabel htmlFor="ticket-mode-filter" className="sr-only">
                Filter by workflow track
              </FieldLabel>
              <NativeSelect
                key={`mode-${filters.mode}`}
                id="ticket-mode-filter"
                name="mode"
                className="h-8 w-auto min-w-[125px] text-[13px]"
                defaultValue={filters.mode}
                onChange={(e) => submit(e.currentTarget.form)}
              >
                <option value="">All tracks</option>
                <option value="planned">planned</option>
                <option value="direct">direct</option>
                <option value="exploration">exploration</option>
              </NativeSelect>
            </Field>

            <Field className="w-auto">
              <FieldLabel htmlFor="ticket-repo-filter" className="sr-only">
                Filter by repository
              </FieldLabel>
              <NativeSelect
                key={`repo-${filters.repoId}`}
                id="ticket-repo-filter"
                name="repo_id"
                className="h-8 w-auto min-w-[145px] text-[13px]"
                defaultValue={filters.repoId}
                onChange={(e) => submit(e.currentTarget.form)}
              >
                <option value="">All repositories</option>
                {repos.map((r) => (
                  <option key={r.id} value={String(r.id)}>
                    {r.slug}
                  </option>
                ))}
              </NativeSelect>
            </Field>

            <Button type="submit" size="sm">
              Filter
            </Button>
            {(filters.q || filters.state || filters.mode || filters.repoId) && (
              <Button asChild variant="ghost" size="sm">
                <Link to="/tickets">Reset</Link>
              </Button>
            )}
          </Form>
        </CardHeader>

        {items.length === 0 ? (
          <Empty>
            <EmptyTitle>No tickets match these filters.</EmptyTitle>
            <EmptyActions>
              <Button type="button" variant="default" size="sm" onClick={openSubmitDrawer}>
                <Plus data-icon="inline-start" />
                Dispatch First Ticket
              </Button>
            </EmptyActions>
          </Empty>
        ) : (
          <div className="w-full overflow-x-auto overscroll-x-contain">
            <div
              role="table"
              aria-label="Tickets work queue"
              aria-rowcount={items.length + 1}
              className="min-w-[445px] min-[821px]:min-w-[840px]"
            >
              <div role="rowgroup">
                <div
                  role="row"
                  aria-rowindex={1}
                  className="console-queue-grid grid items-center gap-2 border-b border-border bg-secondary px-3 py-2 text-[11px] font-semibold uppercase tracking-[0.05em] text-muted-foreground"
                >
                  <span role="columnheader">Ticket</span>
                  <span role="columnheader">Title &amp; Spec</span>
                  <span role="columnheader">Track</span>
                  <span role="columnheader">State</span>
                  <span role="columnheader" className="hidden min-[821px]:block">
                    Priority / Try
                  </span>
                  <span role="columnheader" className="hidden min-[821px]:block">
                    Updated
                  </span>
                  <span role="columnheader" className="hidden text-right min-[821px]:block">
                    Actions
                  </span>
                </div>
              </div>

              <div
                ref={scrollContainerRef}
                role="rowgroup"
                className="relative overflow-y-auto overscroll-contain"
                style={{ height: `${Math.min(VIEWPORT_HEIGHT, Math.max(totalHeight, rowHeight))}px` }}
                onScroll={(e) => handleScroll(e.currentTarget.scrollTop)}
              >
                <div role="none" className="relative" style={{ height: `${totalHeight}px` }}>
                  <div
                    role="none"
                    className="absolute left-0 right-0"
                    style={{ top: `${startIndex * rowHeight}px` }}
                  >
                    {visibleRows.map((ticket, offset) => (
                      <TicketQueueRow
                        key={ticket.id}
                        ticket={ticket}
                        rowIndex={startIndex + offset + 2}
                        rowHeight={rowHeight}
                        serverNowMs={serverNowMs}
                        onFeedback={setFeedback}
                      />
                    ))}
                  </div>
                </div>
              </div>
            </div>
          </div>
        )}
      </Card>
    </>
  );
}
