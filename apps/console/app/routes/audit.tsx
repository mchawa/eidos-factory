import { Form, Link, useActionData, useNavigation, useSearchParams } from "react-router";
import { Archive, CheckCircle2, ScrollText, Settings, Shield } from "lucide-react";

import type { Route } from "./+types/audit";
import { StatusBadge } from "~/components/StatusBadge";
import { ConsoleApiError, createConsoleApiClient } from "~/lib/api.server";
import { formatRelativeAge } from "~/lib/format";
import { requireOperatorSession } from "~/lib/session.server";

export const meta: Route.MetaFunction = () => [
  { title: "Audit Stream & Factory Config — Eidos Factory Console" },
  { name: "description", content: "Immutable operational audit_events log, sanitized factory.yaml view, and archive maintenance." },
];

export async function loader({ request }: Route.LoaderArgs) {
  const session = await requireOperatorSession(request);
  const url = new URL(request.url);
  const actor = url.searchParams.get("actor") || "";
  const eventType = url.searchParams.get("event_type") || "";
  const rawTicketId = url.searchParams.get("ticket_id") || "";
  const ticketId = /^\d+$/.test(rawTicketId) ? Number(rawTicketId) : undefined;

  const client = createConsoleApiClient({ actor: session.actor });
  const [audit, config, overview] = await Promise.all([
    client.listAuditEvents({
      ticketId,
      actor: actor || undefined,
      eventType: eventType || undefined,
      limit: 150,
    }),
    client.getConfig(),
    client.getOverview(),
  ]);

  return {
    audit: audit.items,
    total: audit.total,
    config,
    repos: overview.repos,
    filters: { actor, eventType, ticketId: rawTicketId },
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
  const repoId = parseIntField(formData.get("repo_id"), 1);
  const keepRecent = parseIntField(formData.get("keep_recent"), 15);
  const client = createConsoleApiClient({ actor: session.actor });
  try {
    const res = await client.triggerDeltaArchive({ repo_id: repoId, keep_recent: keepRecent });
    return {
      ok: true,
      message: `Triggered DeltaArchiveWorkflow (${res.workflow_id}) for ${res.repo_slug} keeping ${res.keep_recent} recent deltas.`,
    };
  } catch (err) {
    const message = err instanceof ConsoleApiError ? err.message : "Archive trigger failed.";
    return Response.json({ error: message }, { status: err instanceof ConsoleApiError ? err.status : 500 });
  }
}

export default function AuditAndConfigPage({ loaderData }: Route.ComponentProps) {
  const { audit, total, config, repos, filters, serverNowMs } = loaderData;
  const actionData = useActionData<{ ok?: boolean; message?: string; error?: string }>();
  const navigation = useNavigation();
  const [, setSearchParams] = useSearchParams();
  const busy = navigation.state !== "idle";

  return (
    <>
      <div className="page-header">
        <div>
          <h1 className="page-title">Audit Stream &amp; Factory Configuration</h1>
          <p className="page-subtitle">
            Append-only operational <code className="mono">audit_events</code> and sanitized <code className="mono">factory.yaml</code>{" "}
            settings (environment variable references only — zero secret values).
          </p>
        </div>
      </div>

      {actionData?.message && (
        <div className="banner banner-success" role="status" id="audit-feedback">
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

      <div className="two-col">
        {/* Audit Events Feed */}
        <section className="panel" aria-labelledby="audit-stream-heading">
          <div className="panel-header">
            <h2 id="audit-stream-heading" className="panel-title">
              <ScrollText size={15} />
              Audit Events ({total})
            </h2>
          </div>
          <div className="panel-body" style={{ borderBottom: "1px solid var(--border-subtle)", padding: "10px 16px" }}>
            <Form
              key={`audit-filters-${filters.eventType}-${filters.actor}-${filters.ticketId}`}
              method="get"
              className="filter-bar"
            >
              <input
                id="audit-event-filter"
                name="event_type"
                type="text"
                className="input input-mono"
                placeholder="Event type..."
                defaultValue={filters.eventType}
              />
              <input
                id="audit-actor-filter"
                name="actor"
                type="text"
                className="input input-mono"
                placeholder="Actor..."
                defaultValue={filters.actor}
              />
              <input
                id="audit-ticket-filter"
                name="ticket_id"
                type="text"
                className="input input-mono"
                style={{ width: "110px" }}
                placeholder="Ticket #ID"
                defaultValue={filters.ticketId}
              />
              <button type="submit" className="btn btn-sm">
                Filter
              </button>
              {(filters.actor || filters.eventType || filters.ticketId) && (
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => setSearchParams({})}>
                  Clear
                </button>
              )}
            </Form>
          </div>
          <div className="panel-body-flush table-wrap">
            {audit.length === 0 ? (
              <div className="empty-state">No audit events match the current filter.</div>
            ) : (
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Event</th>
                    <th>Actor</th>
                    <th>Ticket</th>
                    <th>Payload</th>
                    <th>When</th>
                  </tr>
                </thead>
                <tbody>
                  {audit.map((ev, idx) => (
                    <tr key={ev.id ?? `${ev.event_type}-${idx}`}>
                      <td className="mono" style={{ fontWeight: 600 }}>
                        {ev.event_type}
                      </td>
                      <td className="mono">{ev.actor}</td>
                      <td className="mono">
                        {ev.ticket_id ? <Link to={`/tickets/${ev.ticket_id}`}>#{ev.ticket_id}</Link> : "system"}
                      </td>
                      <td>
                        <details>
                          <summary className="mono" style={{ cursor: "pointer", fontSize: "11.5px", color: "var(--ink-secondary)" }}>
                            {Object.keys(ev.payload).length} key(s)
                          </summary>
                          <pre className="code-block" style={{ marginTop: "6px", maxWidth: "320px" }}>
                            {JSON.stringify(ev.payload, null, 2)}
                          </pre>
                        </details>
                      </td>
                      <td className="mono" style={{ color: "var(--ink-muted)", fontSize: "12px" }}>
                        {formatRelativeAge(ev.created_at, serverNowMs)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </section>

        {/* Right Column: Sanitized Config + Maintenance */}
        <div style={{ display: "grid", gap: "16px" }}>
          <section className="panel" aria-labelledby="config-heading">
            <div className="panel-header">
              <h2 id="config-heading" className="panel-title">
                <Settings size={15} />
                Sanitized factory.yaml
              </h2>
              <span className="badge badge-success">
                <Shield size={11} />
                Env names only
              </span>
            </div>
            <div className="panel-body" style={{ display: "grid", gap: "12px", fontSize: "13px" }}>
              <div className="two-col-even" style={{ gap: "10px" }}>
                <div>
                  <span className="kpi-label">Factory / Schema</span>
                  <div className="mono">
                    {config.name} · v{config.schema_version}
                  </div>
                </div>
                <div>
                  <span className="kpi-label">Base Ref / Drift</span>
                  <div className="mono">
                    {config.x_eidos.base_ref} · strict={String(config.x_eidos.strict_drift)}
                  </div>
                </div>
              </div>

              <div>
                <span className="kpi-label">Integrations</span>
                <div style={{ display: "flex", gap: "6px", flexWrap: "wrap", marginTop: "4px" }}>
                  <StatusBadge
                    value={config.integrations.github_enabled ? "merged" : "queued"}
                    label={`github: ${config.integrations.github_enabled ? "enabled" : "off"}`}
                  />
                  <StatusBadge
                    value={config.integrations.gitlab_enabled ? "merged" : "queued"}
                    label={`gitlab: ${config.integrations.gitlab_enabled ? "enabled" : "off"}`}
                  />
                  <StatusBadge
                    value={config.integrations.index_enabled ? "merged" : "queued"}
                    label={`index: ${config.integrations.index_enabled ? "connected" : "off"}`}
                  />
                </div>
              </div>

              <div>
                <span className="kpi-label">Model Providers (Env-Var References Only)</span>
                <table className="data-table" style={{ marginTop: "6px" }}>
                  <thead>
                    <tr>
                      <th>Provider</th>
                      <th>apiKeyEnv</th>
                      <th>Max Runs</th>
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries(config.x_eidos.providers).map(([name, pcfg]) => (
                      <tr key={name}>
                        <td className="mono" style={{ fontWeight: 600 }}>
                          {name}
                        </td>
                        <td className="mono">{pcfg.api_key_env}</td>
                        <td className="mono">{pcfg.max_concurrent_runs}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              <div>
                <span className="kpi-label">Option 1 Spec Approval &amp; Merge Policy</span>
                <div className="mono" style={{ fontSize: "12px", marginTop: "4px", color: "var(--ink-secondary)" }}>
                  label={config.x_eidos.spec_approval.label} · cmd={config.x_eidos.spec_approval.command} · status=
                  {config.x_eidos.spec_approval.status_context}
                  <br />
                  merge={config.x_eidos.merge_policy.mode} · wave_batch_size={config.x_eidos.merge_policy.wave_batch_size}
                </div>
              </div>

              <div>
                <span className="kpi-label">Protected Paths</span>
                <div style={{ display: "flex", gap: "5px", flexWrap: "wrap", marginTop: "4px" }}>
                  {config.x_eidos.protected_paths.map((p) => (
                    <code key={p} className="badge badge-danger">
                      {p}
                    </code>
                  ))}
                </div>
              </div>
            </div>
          </section>

          <section className="panel" aria-labelledby="archive-maint-heading">
            <div className="panel-header">
              <h2 id="archive-maint-heading" className="panel-title">
                <Archive size={15} />
                Delta Archive Maintenance
              </h2>
            </div>
            <div className="panel-body">
              <Form method="post" className="form-grid">
                <div className="two-col-even">
                  <div className="field">
                    <label htmlFor="audit-archive-repo">Repository</label>
                    <select id="audit-archive-repo" name="repo_id" className="select" defaultValue={String(repos[0]?.id ?? 1)}>
                      {repos.length > 0 ? (
                        repos.map((r) => (
                          <option key={r.id} value={r.id}>
                            {r.slug}
                          </option>
                        ))
                      ) : (
                        <option value="1">Primary repo (#1)</option>
                      )}
                    </select>
                  </div>
                  <div className="field">
                    <label htmlFor="audit-archive-keep">Keep Recent Deltas</label>
                    <input
                      id="audit-archive-keep"
                      name="keep_recent"
                      type="number"
                      className="input input-mono"
                      defaultValue={15}
                      min={1}
                      max={500}
                    />
                  </div>
                </div>
                <div>
                  <button id="audit-trigger-archive-btn" type="submit" className="btn btn-primary btn-sm" disabled={busy}>
                    <Archive size={14} />
                    Trigger DeltaArchiveWorkflow
                  </button>
                </div>
              </Form>
            </div>
          </section>
        </div>
      </div>
    </>
  );
}
