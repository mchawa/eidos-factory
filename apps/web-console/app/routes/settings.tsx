import {
  AlertTriangle,
  CheckCircle2,
  Cpu,
  Database,
  HardDrive,
  ScrollText,
  Settings,
} from "lucide-react";
import { useId } from "react";
import {
  Form,
  useActionData,
  useNavigation,
  useOutletContext,
  useSearchParams,
} from "react-router";

import type { ConsoleOutletContext } from "./console-layout";
import type { Route } from "./+types/settings";
import { StatusBadge } from "~/components/StatusBadge";
import { Alert, AlertDescription } from "~/components/ui/alert";
import { Badge } from "~/components/ui/badge";
import { Button } from "~/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "~/components/ui/card";
import { Empty, EmptyDescription } from "~/components/ui/empty";
import { Field, FieldDescription, FieldGroup, FieldLabel } from "~/components/ui/field";
import { Input } from "~/components/ui/input";
import {
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableHeader,
  TableRow,
} from "~/components/ui/table";
import { ApiIndexError, createApiIndexClient, rethrowIfAuthError } from "~/lib/api.server";
import { formatNumber, formatRelativeAge } from "~/lib/format";
import { requireAdminSession } from "~/lib/session.server";
import { parseIntStrict, validatePublicApiUrl } from "~/lib/validation";

const AUDIT_PAGE_SIZE = 50;

export const meta: Route.MetaFunction = ({ loaderData }) => [
  {
    title:
      loaderData && typeof loaderData.auditTotal === "number"
        ? `Settings & Audit (${loaderData.auditTotal}) — Eidos Remote Index Console`
        : "Settings & Audit — Eidos Remote Index Console",
  },
  {
    name: "description",
    content:
      "Configure global remote index server settings, inspect RustFS/S3 & svc-embed health, and review append-only audit events.",
  },
];

export async function loader({ request }: Route.LoaderArgs) {
  const session = requireAdminSession(request);
  const url = new URL(request.url);
  const actor = (url.searchParams.get("actor") ?? "").trim();
  const actionFilter = (url.searchParams.get("action") ?? "").trim();
  const targetType = (url.searchParams.get("target_type") ?? "").trim();
  const page = Math.max(
    1,
    parseIntStrict(url.searchParams.get("page"), { min: 1, defaultValue: 1 }) ?? 1,
  );
  const offset = (page - 1) * AUDIT_PAGE_SIZE;

  const client = createApiIndexClient({
    apiToken: session.token,
    actor: session.actor,
  });

  try {
    const [settings, auditPage] = await Promise.all([
      client.getSettings(),
      client.listAuditEvents({
        actor: actor || undefined,
        action: actionFilter || undefined,
        targetType: targetType || undefined,
        limit: AUDIT_PAGE_SIZE,
        offset,
      }),
    ]);

    return {
      settings,
      audit: auditPage.items,
      auditTotal: auditPage.total,
      page,
      pageSize: AUDIT_PAGE_SIZE,
      filters: { actor, action: actionFilter, targetType },
      serverNowMs: Date.now(),
    };
  } catch (err) {
    rethrowIfAuthError(err, request);
    throw err;
  }
}

export interface SettingsActionResult {
  ok?: boolean;
  message?: string;
  error?: string;
}

export async function action({ request }: Route.ActionArgs) {
  const session = requireAdminSession(request);
  const formData = await request.formData();

  const defaultHistoryDepth = parseIntStrict(formData.get("default_history_depth"), {
    min: 1,
    max: 100_000,
  });
  if (defaultHistoryDepth === null) {
    return Response.json(
      { error: "default_history_depth must be an integer between 1 and 100000." },
      { status: 400 },
    );
  }

  const defaultMaxSnapshots = parseIntStrict(formData.get("default_max_snapshots"), {
    min: 1,
    max: 100,
  });
  if (defaultMaxSnapshots === null) {
    return Response.json(
      { error: "default_max_snapshots must be an integer between 1 and 100." },
      { status: 400 },
    );
  }

  const defaultPollInterval = parseIntStrict(formData.get("default_poll_interval_seconds"), {
    min: 0,
    max: 86_400,
  });
  if (defaultPollInterval === null) {
    return Response.json(
      { error: "default_poll_interval_seconds must be an integer between 0 and 86400." },
      { status: 400 },
    );
  }

  const defaultRateLimitRpm = parseIntStrict(formData.get("default_rate_limit_rpm"), {
    min: 1,
    max: 100_000,
  });
  if (defaultRateLimitRpm === null) {
    return Response.json(
      { error: "default_rate_limit_rpm must be an integer between 1 and 100000." },
      { status: 400 },
    );
  }

  const presignedTtlSeconds = parseIntStrict(formData.get("presigned_ttl_seconds"), {
    min: 30,
    max: 3600,
  });
  if (presignedTtlSeconds === null) {
    return Response.json(
      { error: "presigned_ttl_seconds must be an integer between 30 and 3600." },
      { status: 400 },
    );
  }

  const publicUrlRes = validatePublicApiUrl(String(formData.get("public_api_url") ?? ""));
  if (!publicUrlRes.ok) {
    return Response.json({ error: publicUrlRes.error }, { status: 400 });
  }

  const enableEmbeddings = formData.get("enable_embeddings") === "on";
  const portalEnabled = formData.get("portal_enabled") === "on";
  const presignedRedirectEnabled = formData.get("presigned_redirect_enabled") === "on";

  const client = createApiIndexClient({
    apiToken: session.token,
    actor: session.actor,
  });

  try {
    await client.updateSettings({
      enable_embeddings: enableEmbeddings,
      portal_enabled: portalEnabled,
      default_history_depth: defaultHistoryDepth,
      default_max_snapshots: defaultMaxSnapshots,
      default_poll_interval_seconds: defaultPollInterval,
      public_api_url: publicUrlRes.value,
      default_rate_limit_rpm: defaultRateLimitRpm,
      presigned_redirect_enabled: presignedRedirectEnabled,
      presigned_ttl_seconds: presignedTtlSeconds,
    });

    return {
      ok: true,
      message: "Updated global server settings in PostgreSQL.",
    } satisfies SettingsActionResult;
  } catch (err) {
    rethrowIfAuthError(err, request);
    const message = err instanceof ApiIndexError ? err.message : "Failed to update settings.";
    return Response.json(
      { error: message },
      { status: err instanceof ApiIndexError ? err.status : 500 },
    );
  }
}

export default function ServerSettingsPage({ loaderData }: Route.ComponentProps) {
  const { settings, audit, auditTotal, page, pageSize, filters, serverNowMs } = loaderData;
  const { overview } = useOutletContext<ConsoleOutletContext>();
  const actionData = useActionData<SettingsActionResult>();
  const navigation = useNavigation();
  const [, setSearchParams] = useSearchParams();
  const settingsHeadingId = useId();
  const auditHeadingId = useId();

  const saving = navigation.state === "submitting";
  const totalPages = Math.max(1, Math.ceil(auditTotal / pageSize));
  const hasFilters = Boolean(filters.actor || filters.action || filters.targetType);

  const goToPage = (nextPage: number) => {
    const next = new URLSearchParams();
    if (filters.action) next.set("action", filters.action);
    if (filters.actor) next.set("actor", filters.actor);
    if (filters.targetType) next.set("target_type", filters.targetType);
    if (nextPage > 1) next.set("page", String(nextPage));
    setSearchParams(next);
  };

  return (
    <>
      <div>
        <h1 className="m-0 text-[21px] font-semibold tracking-[-0.02em] text-foreground">
          Server Settings &amp; Audit Log
        </h1>
        <p className="m-0 mt-1 text-[13px] text-ink-secondary">
          Global snapshot/embedding defaults, RustFS &amp; <code className="mono">svc-embed</code>{" "}
          health diagnostics, and immutable operational audit events.
        </p>
      </div>

      {actionData?.message && (
        <Alert id="settings-feedback" variant="success" role="status">
          <CheckCircle2 />
          <AlertDescription>{actionData.message}</AlertDescription>
        </Alert>
      )}
      {actionData?.error && (
        <Alert id="settings-error" variant="danger" role="alert">
          <AlertTriangle />
          <AlertDescription>{actionData.error}</AlertDescription>
        </Alert>
      )}

      {/* Service Health Summary Strip */}
      <section
        className="grid grid-cols-[repeat(auto-fit,minmax(240px,1fr))] gap-3"
        aria-label="Backend infrastructure health"
      >
        <Card>
          <CardContent className="flex min-w-0 flex-col gap-1.5 px-4 py-3.5">
            <div className="flex items-center justify-between gap-2">
              <span className="inline-flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
                <HardDrive className="size-3.5" aria-hidden="true" />
                Object Storage (RustFS / S3)
              </span>
              <StatusBadge
                value={overview?.storage?.healthy ? "healthy" : "degraded"}
                label={overview?.storage?.healthy ? "healthy" : "degraded"}
              />
            </div>
            <div className="mono text-xs text-foreground">
              backend: {overview?.storage?.backend ?? "s3"}
              {overview?.storage?.bucket ? ` · bucket: ${overview.storage.bucket}` : ""}
            </div>
            <span
              className="mono truncate text-xs text-muted-foreground"
              title={overview?.storage?.error ?? overview?.storage?.endpoint ?? undefined}
            >
              {overview?.storage?.error ?? overview?.storage?.endpoint ?? "S3 SigV4 path-style"}
            </span>
          </CardContent>
        </Card>

        <Card>
          <CardContent className="flex min-w-0 flex-col gap-1.5 px-4 py-3.5">
            <div className="flex items-center justify-between gap-2">
              <span className="inline-flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
                <Cpu className="size-3.5" aria-hidden="true" />
                Embed Service (svc-embed)
              </span>
              <StatusBadge
                value={
                  !overview?.embed_service?.enabled
                    ? "disabled"
                    : overview.embed_service.ready
                      ? "ready"
                      : "degraded"
                }
              />
            </div>
            <div className="flex flex-wrap items-center gap-1.5 mono text-xs text-foreground">
              <span>{overview?.embed_service?.model_id ?? "Harrier ONNX"}</span>
              {typeof overview?.embed_service?.workers_ready === "number" && (
                <Badge variant="neutral">
                  {overview.embed_service.workers_ready}/
                  {overview.embed_service.workers_total ?? overview.embed_service.workers_ready}{" "}
                  workers
                </Badge>
              )}
              {overview?.embed_service?.embedding_dim && (
                <Badge variant="info">{overview.embed_service.embedding_dim}d</Badge>
              )}
            </div>
            <span
              className="mono truncate text-xs text-muted-foreground"
              title={overview?.embed_service?.error ?? undefined}
            >
              {overview?.embed_service?.error ?? "Isolated /opt/eidos ONNX pool"}
            </span>
          </CardContent>
        </Card>

        <Card>
          <CardContent className="flex min-w-0 flex-col gap-1.5 px-4 py-3.5">
            <div className="flex items-center justify-between gap-2">
              <span className="inline-flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
                <Database className="size-3.5" aria-hidden="true" />
                PostgreSQL 18 State
              </span>
              <StatusBadge
                value={overview?.database?.healthy ?? Boolean(overview) ? "healthy" : "degraded"}
              />
            </div>
            <div className="mono text-xs text-foreground">
              {overview
                ? `${formatNumber(overview.repos_total)} repos · ${formatNumber(overview.snapshots_total)} snapshots`
                : "Connected via api-index"}
            </div>
            <span className="mono truncate text-xs text-muted-foreground">
              Updated {formatRelativeAge(settings.updated_at, serverNowMs)}
            </span>
          </CardContent>
        </Card>
      </section>

      <div className="grid grid-cols-1 items-start gap-4 min-[1025px]:grid-cols-[minmax(0,1fr)_minmax(0,1.25fr)]">
        {/* Global Server Settings Form */}
        <Card>
          <CardHeader>
            <CardTitle id={settingsHeadingId}>
              <Settings />
              Global Server Settings
            </CardTitle>
            <CardDescription>
              Persisted in PostgreSQL <code className="mono">server_settings</code> singleton row.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <Form
              key={`${settings.updated_at}-${settings.enable_embeddings}-${Boolean(settings.portal_enabled)}-${settings.presigned_redirect_enabled}`}
              method="post"
              aria-labelledby={settingsHeadingId}
              className="flex flex-col gap-4"
            >
              <FieldGroup>
                <label className="inline-flex cursor-pointer items-start gap-2.5 rounded-sm border border-border bg-secondary px-3 py-2.5 text-xs font-medium text-foreground">
                  <input
                    id="settings-enable-embeddings"
                    type="checkbox"
                    name="enable_embeddings"
                    defaultChecked={settings.enable_embeddings}
                    className="mt-0.5 accent-primary"
                  />
                  <span className="flex flex-col gap-0.5">
                    <span>Enable Harrier ONNX Embeddings</span>
                    <span className="font-normal text-muted-foreground">
                      Enables semantic embedding sync during snapshot builds via{" "}
                      <code className="mono">svc-embed</code>.
                    </span>
                  </span>
                </label>

                <label className="inline-flex cursor-pointer items-start gap-2.5 rounded-sm border border-border bg-secondary px-3 py-2.5 text-xs font-medium text-foreground">
                  <input
                    id="settings-portal-enabled"
                    type="checkbox"
                    name="portal_enabled"
                    defaultChecked={Boolean(settings.portal_enabled)}
                    className="mt-0.5 accent-primary"
                  />
                  <span className="flex flex-col gap-0.5">
                    <span>Enable Eidos Living Portal Hosting</span>
                    <span className="font-normal text-muted-foreground">
                      Builds static portal bundles alongside snapshots and serves them from RustFS
                      in a sandboxed origin. Repositories may override this individually.
                    </span>
                  </span>
                </label>

                <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                  <Field>
                    <FieldLabel htmlFor="settings-history-depth">Default History Depth</FieldLabel>
                    <Input
                      id="settings-history-depth"
                      name="default_history_depth"
                      type="number"
                      min={1}
                      max={100000}
                      className="font-mono text-xs"
                      defaultValue={settings.default_history_depth}
                      required
                    />
                  </Field>
                  <Field>
                    <FieldLabel htmlFor="settings-max-snapshots">Default Max Snapshots</FieldLabel>
                    <Input
                      id="settings-max-snapshots"
                      name="default_max_snapshots"
                      type="number"
                      min={1}
                      max={100}
                      className="font-mono text-xs"
                      defaultValue={settings.default_max_snapshots}
                      required
                    />
                  </Field>
                  <Field>
                    <FieldLabel htmlFor="settings-poll-interval">Poll Interval (s)</FieldLabel>
                    <Input
                      id="settings-poll-interval"
                      name="default_poll_interval_seconds"
                      type="number"
                      min={0}
                      max={86400}
                      className="font-mono text-xs"
                      defaultValue={settings.default_poll_interval_seconds}
                      required
                    />
                    <FieldDescription>0 = webhooks only</FieldDescription>
                  </Field>
                </div>

                <Field>
                  <FieldLabel htmlFor="settings-public-api-url">Public API URL</FieldLabel>
                  <Input
                    id="settings-public-api-url"
                    name="public_api_url"
                    type="url"
                    className="font-mono text-xs"
                    autoCorrect="off"
                    autoCapitalize="none"
                    spellCheck={false}
                    defaultValue={settings.public_api_url ?? ""}
                    placeholder="https://index.acme.internal"
                  />
                  <FieldDescription>
                    Used in developer <code className="mono">eidos/eidos.yaml</code> and webhook
                    snippets.
                  </FieldDescription>
                </Field>

                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <Field>
                    <FieldLabel htmlFor="settings-rate-limit-rpm">
                      Default Rate Limit (RPM)
                    </FieldLabel>
                    <Input
                      id="settings-rate-limit-rpm"
                      name="default_rate_limit_rpm"
                      type="number"
                      min={1}
                      max={100000}
                      className="font-mono text-xs"
                      defaultValue={settings.default_rate_limit_rpm}
                      required
                    />
                  </Field>
                  <Field>
                    <FieldLabel htmlFor="settings-presigned-ttl">
                      Presigned URL TTL (s)
                    </FieldLabel>
                    <Input
                      id="settings-presigned-ttl"
                      name="presigned_ttl_seconds"
                      type="number"
                      min={30}
                      max={3600}
                      className="font-mono text-xs"
                      defaultValue={settings.presigned_ttl_seconds}
                      required
                    />
                    <FieldDescription>30–3600 seconds</FieldDescription>
                  </Field>
                </div>

                <label className="inline-flex cursor-pointer items-start gap-2.5 rounded-sm border border-border bg-secondary px-3 py-2.5 text-xs font-medium text-foreground">
                  <input
                    id="settings-presigned-redirect"
                    type="checkbox"
                    name="presigned_redirect_enabled"
                    defaultChecked={settings.presigned_redirect_enabled}
                    className="mt-0.5 accent-primary"
                  />
                  <span className="flex flex-col gap-0.5">
                    <span>Enable 302 Presigned S3/RustFS Redirects</span>
                    <span className="font-normal text-muted-foreground">
                      Offloads binary snapshot download streaming directly to RustFS / S3 using
                      signed GET URLs.
                    </span>
                  </span>
                </label>
              </FieldGroup>

              <div className="flex justify-end">
                <Button
                  id="save-settings-btn"
                  type="submit"
                  variant="default"
                  size="sm"
                  disabled={saving}
                >
                  {saving ? "Saving…" : "Save Server Settings"}
                </Button>
              </div>
            </Form>
          </CardContent>
        </Card>

        {/* Append-Only Audit Events */}
        <Card>
          <CardHeader>
            <CardTitle id={auditHeadingId}>
              <ScrollText />
              Audit Events ({formatNumber(auditTotal)})
            </CardTitle>
          </CardHeader>

          <div className="border-b border-border px-4 py-2.5">
            <Form
              key={`audit-filters-${filters.action}-${filters.actor}-${filters.targetType}`}
              method="get"
              className="flex flex-wrap items-center gap-2"
            >
              <Field className="min-w-[130px] flex-1">
                <FieldLabel htmlFor="audit-action-filter" className="sr-only">
                  Filter by action
                </FieldLabel>
                <Input
                  id="audit-action-filter"
                  name="action"
                  type="text"
                  className="h-8 font-mono text-xs"
                  placeholder="Action…"
                  spellCheck={false}
                  defaultValue={filters.action}
                />
              </Field>
              <Field className="min-w-[120px] flex-1">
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
                  defaultValue={filters.actor}
                />
              </Field>
              <Field className="w-[120px]">
                <FieldLabel htmlFor="audit-target-filter" className="sr-only">
                  Filter by target type
                </FieldLabel>
                <Input
                  id="audit-target-filter"
                  name="target_type"
                  type="text"
                  className="h-8 font-mono text-xs"
                  placeholder="Target type…"
                  spellCheck={false}
                  defaultValue={filters.targetType}
                />
              </Field>
              <Button type="submit" size="sm" variant="default">
                Filter
              </Button>
              {hasFilters && (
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

          <TableContainer tabIndex={0} role="region" aria-labelledby={auditHeadingId}>
            {audit.length === 0 ? (
              <Empty>
                <EmptyDescription>No audit events match the current filter.</EmptyDescription>
              </Empty>
            ) : (
              <Table>
                <TableHeader>
                  <TableRow className="hover:bg-transparent">
                    <TableHead>Action</TableHead>
                    <TableHead>Actor</TableHead>
                    <TableHead>Target</TableHead>
                    <TableHead>Details</TableHead>
                    <TableHead>When</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {audit.map((ev) => (
                    <TableRow key={ev.id}>
                      <TableCell className="mono text-xs font-semibold">{ev.action}</TableCell>
                      <TableCell className="mono text-xs">{ev.actor}</TableCell>
                      <TableCell className="mono text-xs text-ink-secondary">
                        {ev.target_type}
                        {ev.target_id ? `:${ev.target_id}` : ""}
                      </TableCell>
                      <TableCell>
                        <details>
                          <summary className="mono cursor-pointer text-[11.5px] text-ink-secondary">
                            {Object.keys(ev.details ?? {}).length} key(s)
                          </summary>
                          <pre className="m-0 mt-1.5 max-w-[300px] overflow-x-auto rounded-sm border border-border bg-secondary p-2 font-mono text-[11px] break-words whitespace-pre-wrap">
                            {JSON.stringify(ev.details ?? {}, null, 2)}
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

          {totalPages > 1 && (
            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border px-4 py-2.5 text-xs text-muted-foreground">
              <span className="mono">
                Page {page} of {totalPages} ({formatNumber(auditTotal)} total)
              </span>
              <div className="flex items-center gap-1.5">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={page <= 1}
                  onClick={() => goToPage(page - 1)}
                >
                  Previous
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={page >= totalPages}
                  onClick={() => goToPage(page + 1)}
                >
                  Next
                </Button>
              </div>
            </div>
          )}
        </Card>
      </div>
    </>
  );
}
