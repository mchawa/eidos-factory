import { useRef, useState } from "react";
import { Form, Link, useActionData, useNavigation, useOutletContext, useSearchParams } from "react-router";
import { CheckCircle2, Plus, RotateCcw, Search, XCircle } from "lucide-react";

import type { Route } from "./+types/tickets";
import { StatusBadge } from "~/components/StatusBadge";
import { ConsoleApiError, createConsoleApiClient } from "~/lib/api.server";
import { formatRelativeAge, humanizeState, TERMINAL_ERROR_STATES, TICKET_PIPELINE_STAGES } from "~/lib/format";
import { requireOperatorSession } from "~/lib/session.server";
import type { OverviewPayload, SanitizedConfigPayload, TicketMode } from "~/lib/types";

const ROW_HEIGHT = 50;
const VIEWPORT_HEIGHT = 560;
const OVERSCAN = 8;

const ALL_STATES = [...TICKET_PIPELINE_STAGES, ...TERMINAL_ERROR_STATES];

export const meta: Route.MetaFunction = () => [
  { title: "Tickets Queue — Eidos Factory Console" },
  { name: "description", content: "Virtualized high-concurrency ticket queue with filtering, search, and lifecycle actions." },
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

function parseIntegerOrFallback(raw: FormDataEntryValue | null, fallback: number): number {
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
    if (intent === "create_ticket") {
      const repoId = parseIntegerOrFallback(formData.get("repo_id"), 1);
      const title = String(formData.get("title") || "").trim();
      const body = String(formData.get("body") || "");
      const mode = (String(formData.get("mode") || "planned") as TicketMode);
      const provider = String(formData.get("provider") || "anthropic").trim();
      const model = String(formData.get("model") || "claude-sonnet-4-6").trim();
      const priority = parseIntegerOrFallback(formData.get("priority"), 100);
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
      });
      return {
        ok: true,
        ticket_id: res.ticket.id,
        workflow_id: res.workflow_id,
        message: `Dispatched ticket #${res.ticket.id} (${res.workflow_id}).`,
      };
    }

    const ticketId = Number(formData.get("ticket_id") || "0");
    if (!Number.isInteger(ticketId) || ticketId < 1) {
      return Response.json({ error: "Invalid ticket ID." }, { status: 400 });
    }

    if (intent === "cancel_ticket") {
      const res = await client.cancelTicket(ticketId, "Cancelled from Tickets Queue");
      return { ok: true, message: `Cancelled ticket #${ticketId} (released ${res.released_locks} lock(s)).` };
    }

    if (intent === "retry_ticket") {
      const res = await client.retryTicket(ticketId);
      return { ok: true, message: `Retried ticket #${ticketId} → ${res.workflow_id}.` };
    }

    return Response.json({ error: `Unsupported action: ${intent}` }, { status: 400 });
  } catch (err) {
    const message = err instanceof ConsoleApiError ? err.message : "Ticket operation failed.";
    return Response.json({ error: message }, { status: err instanceof ConsoleApiError ? err.status : 500 });
  }
}

export default function TicketsQueuePage({ loaderData }: Route.ComponentProps) {
  const { items, total, filters, serverNowMs } = loaderData;
  const actionData = useActionData<{ ok?: boolean; message?: string; error?: string }>();
  const navigation = useNavigation();
  const [searchParams, setSearchParams] = useSearchParams();
  const { overview, openSubmitDrawer } = useOutletContext<{
    overview: OverviewPayload | null;
    config: SanitizedConfigPayload | null;
    openSubmitDrawer: () => void;
  }>();

  const scrollRef = useRef<HTMLDivElement>(null);
  const [scrollTop, setScrollTop] = useState(0);
  const busy = navigation.state !== "idle";

  const totalHeight = items.length * ROW_HEIGHT;
  const startIndex = Math.max(0, Math.floor(scrollTop / ROW_HEIGHT) - OVERSCAN);
  const visibleCount = Math.ceil(VIEWPORT_HEIGHT / ROW_HEIGHT) + OVERSCAN * 2;
  const endIndex = Math.min(items.length, startIndex + visibleCount);
  const visibleRows = items.slice(startIndex, endIndex);

  const updateFilter = (key: string, value: string) => {
    const next = new URLSearchParams(searchParams);
    if (value) next.set(key, value);
    else next.delete(key);
    setSearchParams(next);
  };

  return (
    <>
      <div className="page-header">
        <div>
          <h1 className="page-title">Tickets Work Queue</h1>
          <p className="page-subtitle">
            Virtualized queue across <span className="mono">{total}</span> matching ticket(s) · Planned, Direct, and Exploration tracks.
          </p>
        </div>
        <div className="header-actions">
          <button
            id="queue-new-ticket-btn"
            type="button"
            className="btn btn-primary btn-sm"
            onClick={openSubmitDrawer}
            disabled={overview?.circuit_breaker.state === "open"}
          >
            <Plus size={14} />
            Dispatch Ticket
          </button>
        </div>
      </div>

      {actionData?.message && (
        <div className="banner banner-success" role="status" id="tickets-feedback">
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

      <section className="panel">
        <div className="panel-header">
          <Form method="get" className="filter-bar" style={{ width: "100%" }}>
            <div style={{ position: "relative", flex: "1 1 220px", maxWidth: "340px" }}>
              <Search
                size={14}
                style={{ position: "absolute", left: "10px", top: "50%", transform: "translateY(-50%)", color: "var(--ink-muted)" }}
              />
              <input
                key={filters.q}
                id="ticket-search-input"
                name="q"
                type="search"
                className="input"
                style={{ width: "100%", paddingLeft: "30px" }}
                placeholder="Search title, #ID, DLT-*, EXP-*, branch..."
                defaultValue={filters.q}
              />
            </div>

            <select
              id="ticket-state-filter"
              name="state"
              className="select"
              value={filters.state}
              onChange={(e) => updateFilter("state", e.target.value)}
            >
              <option value="">All states</option>
              {ALL_STATES.map((st) => (
                <option key={st} value={st}>
                  {humanizeState(st)}
                </option>
              ))}
            </select>

            <select
              id="ticket-mode-filter"
              name="mode"
              className="select"
              value={filters.mode}
              onChange={(e) => updateFilter("mode", e.target.value)}
            >
              <option value="">All tracks</option>
              <option value="planned">planned</option>
              <option value="direct">direct</option>
              <option value="exploration">exploration</option>
            </select>

            <button type="submit" className="btn btn-sm">
              Filter
            </button>
            {(filters.q || filters.state || filters.mode || filters.repoId) && (
              <Link to="/tickets" className="btn btn-ghost btn-sm">
                Reset
              </Link>
            )}
          </Form>
        </div>

        <div className="panel-body-flush table-wrap">
          <div style={{ minWidth: "840px" }}>
            <div className="virtual-header" role="row">
              <span>Ticket</span>
              <span>Title &amp; Spec</span>
              <span>Track</span>
              <span>State</span>
              <span className="hide-mobile">Priority / Try</span>
              <span className="hide-mobile">Updated</span>
              <span className="hide-mobile" style={{ textAlign: "right" }}>
                Actions
              </span>
            </div>

            {items.length === 0 ? (
              <div className="empty-state">
                <strong>No tickets match these filters.</strong>
                <button type="button" className="btn btn-primary btn-sm" onClick={openSubmitDrawer}>
                  <Plus size={14} />
                  Dispatch First Ticket
                </button>
              </div>
            ) : (
              <div
                ref={scrollRef}
                className="virtual-scroll"
                style={{ height: `${Math.min(VIEWPORT_HEIGHT, Math.max(totalHeight, ROW_HEIGHT))}px` }}
                onScroll={(e) => setScrollTop(e.currentTarget.scrollTop)}
              >
              <div style={{ height: `${totalHeight}px`, position: "relative" }}>
                <div style={{ position: "absolute", top: `${startIndex * ROW_HEIGHT}px`, left: 0, right: 0 }}>
                  {visibleRows.map((ticket) => {
                    const retryable = ticket.state === "failed" || ticket.state === "blocked" || ticket.state === "cancelled";
                    const cancellable = ticket.state !== "merged" && ticket.state !== "cancelled";

                    return (
                      <div key={ticket.id} className="virtual-row" style={{ height: `${ROW_HEIGHT}px` }} role="row">
                        <Link to={`/tickets/${ticket.id}`} className="mono" style={{ fontWeight: 600 }}>
                          #{ticket.id}
                        </Link>
                        <div style={{ minWidth: 0 }}>
                          <Link
                            to={`/tickets/${ticket.id}`}
                            style={{
                              color: "var(--ink-primary)",
                              fontWeight: 500,
                              display: "block",
                              overflow: "hidden",
                              textOverflow: "ellipsis",
                              whiteSpace: "nowrap",
                            }}
                            title={ticket.title}
                          >
                            {ticket.title}
                          </Link>
                          <div className="mono" style={{ fontSize: "11px", color: "var(--ink-muted)" }}>
                            {ticket.dlt_id || ticket.exp_id || ticket.repo_slug}
                            {ticket.pr_number ? ` · PR #${ticket.pr_number}` : ""}
                          </div>
                        </div>
                        <span className="badge badge-neutral">{ticket.mode}</span>
                        <div>
                          <StatusBadge value={ticket.state} />
                        </div>
                        <span className="mono hide-mobile" style={{ fontSize: "12px", color: "var(--ink-secondary)" }}>
                          P{ticket.priority} · {ticket.attempts}/{ticket.max_attempts}
                        </span>
                        <span className="mono hide-mobile" style={{ fontSize: "11.5px", color: "var(--ink-muted)" }}>
                          {formatRelativeAge(ticket.updated_at, serverNowMs)}
                        </span>
                        <div
                          className="hide-mobile"
                          style={{ display: "flex", justifyContent: "flex-end", gap: "4px" }}
                        >
                          {retryable && (
                            <Form method="post">
                              <input type="hidden" name="intent" value="retry_ticket" />
                              <input type="hidden" name="ticket_id" value={ticket.id} />
                              <button
                                id={`retry-ticket-${ticket.id}`}
                                type="submit"
                                className="btn btn-sm"
                                disabled={busy}
                                title="Retry ticket"
                              >
                                <RotateCcw size={12} />
                                Retry
                              </button>
                            </Form>
                          )}
                          {cancellable && (
                            <Form method="post">
                              <input type="hidden" name="intent" value="cancel_ticket" />
                              <input type="hidden" name="ticket_id" value={ticket.id} />
                              <button
                                id={`cancel-ticket-${ticket.id}`}
                                type="submit"
                                className="btn btn-danger btn-sm"
                                disabled={busy}
                                title="Cancel ticket and release locks"
                              >
                                <XCircle size={12} />
                              </button>
                            </Form>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            </div>
          )}
          </div>
        </div>
      </section>
    </>
  );
}
