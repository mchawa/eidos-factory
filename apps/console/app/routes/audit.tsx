import { Archive, CheckCircle2, ScrollText, Settings, Shield } from "lucide-react";
import { Form, Link, useActionData, useNavigation, useOutletContext, useSearchParams } from "react-router";

import type { ConsoleOutletContext } from "./console-layout";
import type { Route } from "./+types/audit";
import { StatusBadge } from "~/components/StatusBadge";
import { Alert, AlertDescription } from "~/components/ui/alert";
import { Badge } from "~/components/ui/badge";
import { Button } from "~/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "~/components/ui/card";
import { Empty, EmptyDescription } from "~/components/ui/empty";
import { Field, FieldGroup, FieldLabel } from "~/components/ui/field";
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
import { formatRelativeAge } from "~/lib/format";
import { requireOperatorSession } from "~/lib/session.server";
import { parseIntStrict } from "~/lib/validation";

export const meta: Route.MetaFunction = () => [
  { title: "Audit Stream & Factory Config — Eidos Factory Console" },
  {
    name: "description",
    content: "Immutable operational audit_events log, sanitized PostgreSQL 18 settings view, and archive maintenance.",
  },
];

export async function loader({ request }: Route.LoaderArgs) {
  const session = await requireOperatorSession(request);
  const url = new URL(request.url);
  const actor = url.searchParams.get("actor") || "";
  const eventType = url.searchParams.get("event_type") || "";
  const rawTicketId = url.searchParams.get("ticket_id") || "";
  const ticketId = /^\d+$/.test(rawTicketId) ? Number(rawTicketId) : undefined;

  const client = createConsoleApiClient({ actor: session.actor });
  const audit = await client.listAuditEvents({
    ticketId,
    actor: actor || undefined,
    eventType: eventType || undefined,
    limit: 150,
  });

  return {
    audit: audit.items,
    total: audit.total,
    filters: { actor, eventType, ticketId: rawTicketId },
    serverNowMs: Date.now(),
  };
}

export async function action({ request }: Route.ActionArgs) {
  const session = await requireOperatorSession(request);
  const formData = await request.formData();
  const repoId = parseIntStrict(formData.get("repo_id"), {
    min: 1,
    max: 1_000_000,
    defaultValue: 1,
  });
  const keepRecent = parseIntStrict(formData.get("keep_recent"), {
    min: 1,
    max: 500,
    defaultValue: 15,
  });
  if (repoId === null) {
    return Response.json({ error: "repo_id must be a positive integer." }, { status: 400 });
  }
  if (keepRecent === null) {
    return Response.json(
      { error: "keep_recent must be an integer between 1 and 500." },
      { status: 400 },
    );
  }
  const client = createConsoleApiClient({ actor: session.actor });
  try {
    const res = await client.triggerDeltaArchive({ repo_id: repoId, keep_recent: keepRecent });
    return {
      ok: true,
      message: `Triggered DeltaArchiveWorkflow (${res.workflow_id}) for ${res.repo_slug} keeping ${res.keep_recent} recent deltas.`,
    };
  } catch (err) {
    const message = err instanceof ConsoleApiError ? err.message : "Archive trigger failed.";
    return Response.json(
      { error: message },
      { status: err instanceof ConsoleApiError ? err.status : 500 },
    );
  }
}

export default function AuditAndConfigPage({ loaderData }: Route.ComponentProps) {
  const { audit, total, filters, serverNowMs } = loaderData;
  const { config, overview, deploymentMode } = useOutletContext<ConsoleOutletContext>();
  const actionData = useActionData<{ ok?: boolean; message?: string; error?: string }>();
  const navigation = useNavigation();
  const [, setSearchParams] = useSearchParams();
  const archiveBusy = navigation.state === "submitting";
  const repos = overview?.repos ?? [];
  const isIndexOnly = deploymentMode === "index_only";

  return (
    <>
      <div>
        <h1 className="m-0 text-[21px] font-semibold tracking-[-0.02em] text-foreground">
          Audit Stream &amp; Factory Configuration
        </h1>
        <p className="m-0 mt-1 text-[13px] text-ink-secondary">
          Append-only operational <code className="mono">audit_events</code> and sanitized
          PostgreSQL 18 settings (environment variable references only — zero secret values).{" "}
          <Link
            to={isIndexOnly ? "/index" : "/agents?tab=settings"}
            className="text-primary hover:underline"
          >
            {isIndexOnly ? "Manage remote index & repositories" : "Edit settings & repositories"}
          </Link>
          .
        </p>
      </div>

      {actionData?.message && (
        <Alert variant="success" role="status" id="audit-feedback">
          <CheckCircle2 />
          <AlertDescription>{actionData.message}</AlertDescription>
        </Alert>
      )}
      {actionData?.error && (
        <Alert variant="danger" role="alert">
          <AlertDescription>{actionData.error}</AlertDescription>
        </Alert>
      )}

      <div className="grid grid-cols-1 items-start gap-4 min-[1025px]:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)]">
        <Card>
          <CardHeader>
            <CardTitle id="audit-stream-heading">
              <ScrollText />
              Audit Events ({total})
            </CardTitle>
          </CardHeader>
          <div className="border-b border-border px-4 py-2.5">
            <Form
              key={`audit-filters-${filters.eventType}-${filters.actor}-${filters.ticketId}`}
              method="get"
              className="flex flex-wrap items-center gap-2"
            >
              <Field className="w-auto min-w-[150px]">
                <FieldLabel htmlFor="audit-event-filter" className="sr-only">
                  Filter by event type
                </FieldLabel>
                <Input
                  id="audit-event-filter"
                  name="event_type"
                  type="text"
                  className="h-8 font-mono text-xs"
                  placeholder="Event type…"
                  spellCheck={false}
                  autoComplete="off"
                  defaultValue={filters.eventType}
                />
              </Field>
              <Field className="w-auto min-w-[150px]">
                <FieldLabel htmlFor="audit-actor-filter" className="sr-only">
                  Filter by actor
                </FieldLabel>
                <Input
                  id="audit-actor-filter"
                  name="actor"
                  type="text"
                  className="h-8 font-mono text-xs"
                  placeholder="Actor…"
                  spellCheck={false}
                  autoComplete="off"
                  defaultValue={filters.actor}
                />
              </Field>
              <Field className="w-[110px]">
                <FieldLabel htmlFor="audit-ticket-filter" className="sr-only">
                  Filter by ticket ID
                </FieldLabel>
                <Input
                  id="audit-ticket-filter"
                  name="ticket_id"
                  type="text"
                  inputMode="numeric"
                  className="h-8 font-mono text-xs"
                  placeholder="Ticket #ID…"
                  autoComplete="off"
                  defaultValue={filters.ticketId}
                />
              </Field>
              <Button type="submit" size="sm">
                Filter
              </Button>
              {(filters.actor || filters.eventType || filters.ticketId) && (
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  onClick={() => setSearchParams({})}
                >
                  Clear
                </Button>
              )}
            </Form>
          </div>
          <TableContainer>
            {audit.length === 0 ? (
              <Empty>
                <EmptyDescription>No audit events match the current filter.</EmptyDescription>
              </Empty>
            ) : (
              <Table>
                <TableHeader>
                  <TableRow className="hover:bg-transparent">
                    <TableHead>Event</TableHead>
                    <TableHead>Actor</TableHead>
                    <TableHead>Ticket</TableHead>
                    <TableHead>Payload</TableHead>
                    <TableHead>When</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {audit.map((ev, idx) => (
                    <TableRow key={ev.id ?? `${ev.event_type}-${idx}`}>
                      <TableCell className="mono font-semibold">{ev.event_type}</TableCell>
                      <TableCell className="mono">{ev.actor}</TableCell>
                      <TableCell className="mono">
                        {ev.ticket_id ? (
                          <Link to={`/tickets/${ev.ticket_id}`} className="hover:underline">
                            #{ev.ticket_id}
                          </Link>
                        ) : (
                          "system"
                        )}
                      </TableCell>
                      <TableCell>
                        <details>
                          <summary className="mono cursor-pointer text-[11.5px] text-ink-secondary">
                            {Object.keys(ev.payload).length} key(s)
                          </summary>
                          <pre className="m-0 mt-1.5 max-w-[320px] overflow-x-auto rounded-sm border border-border bg-secondary p-2.5 font-mono text-xs break-words whitespace-pre-wrap">
                            {JSON.stringify(ev.payload, null, 2)}
                          </pre>
                        </details>
                      </TableCell>
                      <TableCell className="mono text-xs text-muted-foreground">
                        {formatRelativeAge(ev.created_at, serverNowMs)}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </TableContainer>
        </Card>

        <div className="flex flex-col gap-4">
          <Card>
            <CardHeader>
              <CardTitle id="config-heading">
                <Settings />
                Sanitized Factory Settings (PostgreSQL 18)
              </CardTitle>
              <Badge variant="success">
                <Shield />
                Env names only
              </Badge>
            </CardHeader>
            {!config ? (
              <CardContent>
                <Alert variant="danger" role="alert">
                  <AlertDescription>Configuration is temporarily unavailable.</AlertDescription>
                </Alert>
              </CardContent>
            ) : (
              <CardContent className="flex flex-col gap-3 text-[13px]">
                <div className="grid grid-cols-2 gap-2.5">
                  <div>
                    <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
                      Factory / Schema
                    </span>
                    <div className="mono">
                      {config.name} · v{config.schema_version}
                    </div>
                  </div>
                  <div>
                    <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
                      Base Ref / Drift
                    </span>
                    <div className="mono">
                      {config.x_eidos.base_ref} · strict={String(config.x_eidos.strict_drift)}
                    </div>
                  </div>
                </div>

                <div>
                  <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
                    Integrations
                  </span>
                  <div className="mt-1 flex flex-wrap gap-1.5">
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
                  <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
                    Model Providers (Env-Var References Only)
                  </span>
                  <Table className="mt-1.5">
                    <TableHeader>
                      <TableRow className="hover:bg-transparent">
                        <TableHead>Provider</TableHead>
                        <TableHead>apiKeyEnv</TableHead>
                        <TableHead>Max Runs</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {Object.entries(config.x_eidos.providers).map(([name, pcfg]) => (
                        <TableRow key={name}>
                          <TableCell className="mono font-semibold">{name}</TableCell>
                          <TableCell className="mono">{pcfg.api_key_env}</TableCell>
                          <TableCell className="mono">{pcfg.max_concurrent_runs}</TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </div>

                <div>
                  <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
                    Option 1 Spec Approval &amp; Merge Policy
                  </span>
                  <div className="mono mt-1 text-xs text-ink-secondary">
                    label={config.x_eidos.spec_approval.label} · cmd=
                    {config.x_eidos.spec_approval.command} · status=
                    {config.x_eidos.spec_approval.status_context}
                    <br />
                    merge={config.x_eidos.merge_policy.mode} · wave_batch_size=
                    {config.x_eidos.merge_policy.wave_batch_size}
                  </div>
                </div>

                <div>
                  <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
                    Protected Paths
                  </span>
                  <div className="mt-1 flex flex-wrap gap-1.5">
                    {config.x_eidos.protected_paths.map((p) => (
                      <Badge key={p} variant="danger">
                        {p}
                      </Badge>
                    ))}
                  </div>
                </div>
              </CardContent>
            )}
          </Card>

          {!isIndexOnly && (
            <Card>
              <CardHeader>
                <CardTitle id="archive-maint-heading">
                  <Archive />
                  Delta Archive Maintenance
                </CardTitle>
              </CardHeader>
              <CardContent>
                <Form method="post" className="flex flex-col gap-3">
                  <FieldGroup>
                    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                      <Field>
                        <FieldLabel htmlFor="audit-archive-repo">Repository</FieldLabel>
                        <NativeSelect
                          id="audit-archive-repo"
                          name="repo_id"
                          defaultValue={String(repos[0]?.id ?? 1)}
                        >
                          {repos.length > 0 ? (
                            repos.map((r) => (
                              <option key={r.id} value={r.id}>
                                {r.slug}
                              </option>
                            ))
                          ) : (
                            <option value="1">Primary repo (#1)</option>
                          )}
                        </NativeSelect>
                      </Field>
                      <Field>
                        <FieldLabel htmlFor="audit-archive-keep">Keep Recent Deltas</FieldLabel>
                        <Input
                          id="audit-archive-keep"
                          name="keep_recent"
                          type="number"
                          className="font-mono text-xs"
                          defaultValue={15}
                          min={1}
                          max={500}
                        />
                      </Field>
                    </div>
                  </FieldGroup>
                  <div>
                    <Button
                      id="audit-trigger-archive-btn"
                      type="submit"
                      variant="default"
                      size="sm"
                      disabled={archiveBusy}
                    >
                      <Archive data-icon="inline-start" />
                      {archiveBusy ? "Triggering…" : "Trigger DeltaArchiveWorkflow"}
                    </Button>
                  </div>
                </Form>
              </CardContent>
            </Card>
          )}
        </div>
      </div>
    </>
  );
}
