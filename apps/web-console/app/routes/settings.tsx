import {
  AlertTriangle,
  CheckCircle2,
  Cpu,
  Database,
  HardDrive,
  Pencil,
  Plus,
  Radar,
  RefreshCw,
  ScrollText,
  Settings,
  Trash2,
} from "lucide-react";
import { useEffect, useId, useState } from "react";
import {
  Form,
  useActionData,
  useFetcher,
  useNavigation,
  useOutletContext,
  useSearchParams,
} from "react-router";

import type { ConsoleOutletContext } from "./console-layout";
import type { Route } from "./+types/settings";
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
  CardTitle,
} from "~/components/ui/card";
import { Empty, EmptyDescription } from "~/components/ui/empty";
import { Field, FieldDescription, FieldGroup, FieldLabel } from "~/components/ui/field";
import { Input } from "~/components/ui/input";
import { NativeSelect } from "~/components/ui/native-select";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "~/components/ui/sheet";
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
import type { DiscoveryForge, DiscoverySourceRecord } from "~/lib/types";
import {
  parseIntStrict,
  parseTopicFilterInput,
  validateDiscoveryApiBaseUrl,
  validateDiscoveryRegex,
  validateEnvVarRef,
  validateOrgOrGroup,
  validatePublicApiUrl,
} from "~/lib/validation";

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
      "Configure global remote index server settings, GitHub/GitLab auto-discovery sources, RustFS/S3 & svc-embed health, and review append-only audit events.",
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
    const [settings, auditPage, discoveryPage] = await Promise.all([
      client.getSettings(),
      client.listAuditEvents({
        actor: actor || undefined,
        action: actionFilter || undefined,
        targetType: targetType || undefined,
        limit: AUDIT_PAGE_SIZE,
        offset,
      }),
      client.listDiscoverySources({ limit: 200, offset: 0 }),
    ]);

    return {
      settings,
      audit: auditPage.items,
      auditTotal: auditPage.total,
      discoverySources: discoveryPage.items,
      discoveryTotal: discoveryPage.total,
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
  intent?: string;
  message?: string;
  error?: string;
}

export async function action({ request }: Route.ActionArgs) {
  const session = requireAdminSession(request);
  const formData = await request.formData();
  const rawIntent = formData.get("intent");
  const intent = rawIntent === null ? "save_settings" : String(rawIntent).trim();

  const client = createApiIndexClient({
    apiToken: session.token,
    actor: session.actor,
  });

  if (intent === "sync_discovery_source") {
    const sourceId = parseIntStrict(formData.get("source_id"), { min: 1 });
    if (sourceId === null) {
      return Response.json({ error: "Invalid discovery source ID.", intent }, { status: 400 });
    }
    try {
      const res = await client.triggerDiscoverySourceSync(sourceId);
      return {
        ok: true,
        intent,
        message: `Queued discovery sync for ${res.discovery_source.forge}:${res.discovery_source.org_or_group}.`,
      } satisfies SettingsActionResult;
    } catch (err) {
      rethrowIfAuthError(err, request);
      const message = err instanceof ApiIndexError ? err.message : "Failed to trigger discovery sync.";
      return Response.json(
        { error: message, intent },
        { status: err instanceof ApiIndexError ? err.status : 500 },
      );
    }
  }

  if (intent === "toggle_discovery_source") {
    const sourceId = parseIntStrict(formData.get("source_id"), { min: 1 });
    if (sourceId === null) {
      return Response.json({ error: "Invalid discovery source ID.", intent }, { status: 400 });
    }
    const enabled = String(formData.get("enabled") ?? "") === "true";
    try {
      const updated = await client.updateDiscoverySource(sourceId, { enabled });
      return {
        ok: true,
        intent,
        message: `${enabled ? "Enabled" : "Paused"} discovery source ${updated.forge}:${updated.org_or_group}.`,
      } satisfies SettingsActionResult;
    } catch (err) {
      rethrowIfAuthError(err, request);
      const message = err instanceof ApiIndexError ? err.message : "Failed to update discovery source.";
      return Response.json(
        { error: message, intent },
        { status: err instanceof ApiIndexError ? err.status : 500 },
      );
    }
  }

  if (intent === "delete_discovery_source") {
    const sourceId = parseIntStrict(formData.get("source_id"), { min: 1 });
    if (sourceId === null) {
      return Response.json({ error: "Invalid discovery source ID.", intent }, { status: 400 });
    }
    try {
      await client.deleteDiscoverySource(sourceId);
      return {
        ok: true,
        intent,
        message: `Deleted discovery source #${sourceId}. Existing repositories and audit events were preserved.`,
      } satisfies SettingsActionResult;
    } catch (err) {
      rethrowIfAuthError(err, request);
      const message = err instanceof ApiIndexError ? err.message : "Failed to delete discovery source.";
      return Response.json(
        { error: message, intent },
        { status: err instanceof ApiIndexError ? err.status : 500 },
      );
    }
  }

  if (intent === "create_discovery_source") {
    const rawForge = String(formData.get("forge") ?? "").trim().toLowerCase();
    if (rawForge !== "github" && rawForge !== "gitlab") {
      return Response.json(
        { error: "Discovery forge must be 'github' or 'gitlab'.", intent },
        { status: 400 },
      );
    }
    const forge: DiscoveryForge = rawForge;
    const orgRes = validateOrgOrGroup(forge, String(formData.get("org_or_group") ?? ""));
    if (!orgRes.ok) {
      return Response.json({ error: orgRes.error, intent }, { status: 400 });
    }
    const apiBaseRes = validateDiscoveryApiBaseUrl(String(formData.get("api_base_url") ?? ""));
    if (!apiBaseRes.ok) {
      return Response.json({ error: apiBaseRes.error, intent }, { status: 400 });
    }
    const tokenEnvRes = validateEnvVarRef(String(formData.get("token_env") ?? ""), "token_env");
    if (!tokenEnvRes.ok) {
      return Response.json({ error: tokenEnvRes.error, intent }, { status: 400 });
    }
    const webhookEnvRes = validateEnvVarRef(
      String(formData.get("webhook_secret_env") ?? ""),
      "webhook_secret_env",
    );
    if (!webhookEnvRes.ok) {
      return Response.json({ error: webhookEnvRes.error, intent }, { status: 400 });
    }
    const topicsRes = parseTopicFilterInput(String(formData.get("topic_filter") ?? ""));
    if (!topicsRes.ok) {
      return Response.json({ error: topicsRes.error, intent }, { status: 400 });
    }
    const includeRes = validateDiscoveryRegex(String(formData.get("include_regex") ?? ""), "include_regex");
    if (!includeRes.ok) {
      return Response.json({ error: includeRes.error, intent }, { status: 400 });
    }
    const excludeRes = validateDiscoveryRegex(String(formData.get("exclude_regex") ?? ""), "exclude_regex");
    if (!excludeRes.ok) {
      return Response.json({ error: excludeRes.error, intent }, { status: 400 });
    }
    const syncInterval = parseIntStrict(formData.get("sync_interval_seconds"), {
      min: 0,
      max: 86_400,
      defaultValue: 3600,
    });
    if (syncInterval === null || (syncInterval > 0 && syncInterval < 60)) {
      return Response.json(
        { error: "sync_interval_seconds must be 0 (manual only) or between 60 and 86400.", intent },
        { status: 400 },
      );
    }

    try {
      const created = await client.createDiscoverySource({
        forge,
        org_or_group: orgRes.value,
        api_base_url: apiBaseRes.value,
        token_env: tokenEnvRes.value,
        webhook_secret_env: webhookEnvRes.value,
        require_eidos_dir: formData.get("require_eidos_dir") === "on",
        topic_filter: topicsRes.value,
        include_regex: includeRes.value,
        exclude_regex: excludeRes.value,
        default_index_enabled: formData.get("default_index_enabled") === "on",
        auto_provision_webhook: formData.get("auto_provision_webhook") === "on",
        sync_interval_seconds: syncInterval,
        enabled: formData.get("enabled") === "on",
      });
      return {
        ok: true,
        intent,
        message: `Added discovery source ${created.forge}:${created.org_or_group}.`,
      } satisfies SettingsActionResult;
    } catch (err) {
      rethrowIfAuthError(err, request);
      const message = err instanceof ApiIndexError ? err.message : "Failed to create discovery source.";
      return Response.json(
        { error: message, intent },
        { status: err instanceof ApiIndexError ? err.status : 500 },
      );
    }
  }

  if (intent === "update_discovery_source") {
    const sourceId = parseIntStrict(formData.get("source_id"), { min: 1 });
    if (sourceId === null) {
      return Response.json({ error: "Invalid discovery source ID.", intent }, { status: 400 });
    }
    const apiBaseRes = validateDiscoveryApiBaseUrl(String(formData.get("api_base_url") ?? ""));
    if (!apiBaseRes.ok) {
      return Response.json({ error: apiBaseRes.error, intent }, { status: 400 });
    }
    const tokenEnvRes = validateEnvVarRef(String(formData.get("token_env") ?? ""), "token_env");
    if (!tokenEnvRes.ok) {
      return Response.json({ error: tokenEnvRes.error, intent }, { status: 400 });
    }
    const webhookEnvRes = validateEnvVarRef(
      String(formData.get("webhook_secret_env") ?? ""),
      "webhook_secret_env",
    );
    if (!webhookEnvRes.ok) {
      return Response.json({ error: webhookEnvRes.error, intent }, { status: 400 });
    }
    const topicsRes = parseTopicFilterInput(String(formData.get("topic_filter") ?? ""));
    if (!topicsRes.ok) {
      return Response.json({ error: topicsRes.error, intent }, { status: 400 });
    }
    const includeRes = validateDiscoveryRegex(String(formData.get("include_regex") ?? ""), "include_regex");
    if (!includeRes.ok) {
      return Response.json({ error: includeRes.error, intent }, { status: 400 });
    }
    const excludeRes = validateDiscoveryRegex(String(formData.get("exclude_regex") ?? ""), "exclude_regex");
    if (!excludeRes.ok) {
      return Response.json({ error: excludeRes.error, intent }, { status: 400 });
    }
    const syncInterval = parseIntStrict(formData.get("sync_interval_seconds"), {
      min: 0,
      max: 86_400,
      defaultValue: 3600,
    });
    if (syncInterval === null || (syncInterval > 0 && syncInterval < 60)) {
      return Response.json(
        { error: "sync_interval_seconds must be 0 (manual only) or between 60 and 86400.", intent },
        { status: 400 },
      );
    }

    try {
      const updated = await client.updateDiscoverySource(sourceId, {
        api_base_url: apiBaseRes.value,
        token_env: tokenEnvRes.value,
        webhook_secret_env: webhookEnvRes.value,
        require_eidos_dir: formData.get("require_eidos_dir") === "on",
        topic_filter: topicsRes.value,
        include_regex: includeRes.value,
        exclude_regex: excludeRes.value,
        default_index_enabled: formData.get("default_index_enabled") === "on",
        auto_provision_webhook: formData.get("auto_provision_webhook") === "on",
        sync_interval_seconds: syncInterval,
        enabled: formData.get("enabled") === "on",
      });
      return {
        ok: true,
        intent,
        message: `Updated discovery source ${updated.forge}:${updated.org_or_group}.`,
      } satisfies SettingsActionResult;
    } catch (err) {
      rethrowIfAuthError(err, request);
      const message = err instanceof ApiIndexError ? err.message : "Failed to update discovery source.";
      return Response.json(
        { error: message, intent },
        { status: err instanceof ApiIndexError ? err.status : 500 },
      );
    }
  }

  if (intent !== "save_settings") {
    return Response.json({ error: `Unknown settings action intent '${intent}'.`, intent }, { status: 400 });
  }

  const defaultHistoryDepth = parseIntStrict(formData.get("default_history_depth"), {
    min: 1,
    max: 100_000,
  });
  if (defaultHistoryDepth === null) {
    return Response.json(
      { error: "default_history_depth must be an integer between 1 and 100000.", intent: "save_settings" },
      { status: 400 },
    );
  }

  const defaultMaxSnapshots = parseIntStrict(formData.get("default_max_snapshots"), {
    min: 1,
    max: 100,
  });
  if (defaultMaxSnapshots === null) {
    return Response.json(
      { error: "default_max_snapshots must be an integer between 1 and 100.", intent: "save_settings" },
      { status: 400 },
    );
  }

  const defaultPollInterval = parseIntStrict(formData.get("default_poll_interval_seconds"), {
    min: 0,
    max: 86_400,
  });
  if (defaultPollInterval === null) {
    return Response.json(
      { error: "default_poll_interval_seconds must be an integer between 0 and 86400.", intent: "save_settings" },
      { status: 400 },
    );
  }

  const defaultRateLimitRpm = parseIntStrict(formData.get("default_rate_limit_rpm"), {
    min: 1,
    max: 100_000,
  });
  if (defaultRateLimitRpm === null) {
    return Response.json(
      { error: "default_rate_limit_rpm must be an integer between 1 and 100000.", intent: "save_settings" },
      { status: 400 },
    );
  }

  const presignedTtlSeconds = parseIntStrict(formData.get("presigned_ttl_seconds"), {
    min: 30,
    max: 3600,
  });
  if (presignedTtlSeconds === null) {
    return Response.json(
      { error: "presigned_ttl_seconds must be an integer between 30 and 3600.", intent: "save_settings" },
      { status: 400 },
    );
  }

  const publicUrlRes = validatePublicApiUrl(String(formData.get("public_api_url") ?? ""));
  if (!publicUrlRes.ok) {
    return Response.json({ error: publicUrlRes.error, intent: "save_settings" }, { status: 400 });
  }

  const enableEmbeddings = formData.get("enable_embeddings") === "on";
  const portalEnabled = formData.get("portal_enabled") === "on";
  const presignedRedirectEnabled = formData.get("presigned_redirect_enabled") === "on";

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
      intent: "save_settings",
      message: "Updated global server settings in PostgreSQL.",
    } satisfies SettingsActionResult;
  } catch (err) {
    rethrowIfAuthError(err, request);
    const message = err instanceof ApiIndexError ? err.message : "Failed to update settings.";
    return Response.json(
      { error: message, intent: "save_settings" },
      { status: err instanceof ApiIndexError ? err.status : 500 },
    );
  }
}

function CreateDiscoverySourceSheet({
  onSuccess,
  onClose,
}: {
  onSuccess: (message: string) => void;
  onClose: () => void;
}) {
  const fetcher = useFetcher<SettingsActionResult>();
  const [forge, setForge] = useState<DiscoveryForge>("github");
  const busy = fetcher.state !== "idle";

  useEffect(() => {
    if (fetcher.state === "idle" && fetcher.data?.ok && fetcher.data.message) {
      onSuccess(fetcher.data.message);
      onClose();
    }
  }, [fetcher.state, fetcher.data, onSuccess, onClose]);

  return (
    <Sheet open onOpenChange={(open) => !open && onClose()}>
      <SheetContent className="overflow-y-auto sm:max-w-[520px]">
        <SheetHeader>
          <SheetTitle>Add Discovery Source</SheetTitle>
          <SheetDescription>
            Automatically enumerate a GitHub Organization or GitLab Group. Credentials accept
            uppercase environment variable names only — never raw tokens.
          </SheetDescription>
        </SheetHeader>

        {fetcher.data?.error && (
          <Alert variant="danger" role="alert" className="mt-3">
            <AlertTriangle />
            <AlertDescription>{fetcher.data.error}</AlertDescription>
          </Alert>
        )}

        <fetcher.Form method="post" className="mt-4 flex flex-col gap-3.5">
          <input type="hidden" name="intent" value="create_discovery_source" />
          <FieldGroup>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <Field>
                <FieldLabel htmlFor="disc-forge">Forge</FieldLabel>
                <NativeSelect
                  id="disc-forge"
                  name="forge"
                  value={forge}
                  onChange={(e) => setForge(e.target.value as DiscoveryForge)}
                >
                  <option value="github">GitHub Organization</option>
                  <option value="gitlab">GitLab Group</option>
                </NativeSelect>
              </Field>
              <Field>
                <FieldLabel htmlFor="disc-org">
                  {forge === "github" ? "GitHub Org" : "GitLab Group Path"}
                </FieldLabel>
                <Input
                  id="disc-org"
                  name="org_or_group"
                  type="text"
                  className="font-mono text-xs"
                  placeholder={forge === "github" ? "acme" : "acme/platform"}
                  spellCheck={false}
                  required
                />
              </Field>
            </div>

            <Field>
              <FieldLabel htmlFor="disc-api-base-url">API Base URL (optional)</FieldLabel>
              <Input
                id="disc-api-base-url"
                name="api_base_url"
                type="url"
                className="font-mono text-xs"
                placeholder={
                  forge === "github"
                    ? "https://api.github.com"
                    : "https://gitlab.com"
                }
                spellCheck={false}
              />
              <FieldDescription>
                Leave blank for github.com / gitlab.com; private http:// hosts require server allowlist.
              </FieldDescription>
            </Field>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <Field>
                <FieldLabel htmlFor="disc-token-env">Token Env Var Name</FieldLabel>
                <Input
                  id="disc-token-env"
                  name="token_env"
                  type="text"
                  className="font-mono text-xs"
                  placeholder={forge === "github" ? "GITHUB_TOKEN" : "GITLAB_TOKEN"}
                  spellCheck={false}
                />
              </Field>
              <Field>
                <FieldLabel htmlFor="disc-webhook-env">Webhook Secret Env Var</FieldLabel>
                <Input
                  id="disc-webhook-env"
                  name="webhook_secret_env"
                  type="text"
                  className="font-mono text-xs"
                  placeholder={
                    forge === "github" ? "GITHUB_WEBHOOK_SECRET" : "GITLAB_WEBHOOK_TOKEN"
                  }
                  spellCheck={false}
                />
              </Field>
            </div>

            <Field>
              <FieldLabel htmlFor="disc-topics">Topic Filter (optional, comma-separated)</FieldLabel>
              <Input
                id="disc-topics"
                name="topic_filter"
                type="text"
                className="font-mono text-xs"
                placeholder="eidos, backend"
                spellCheck={false}
              />
            </Field>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <Field>
                <FieldLabel htmlFor="disc-include-regex">Include Regex (optional)</FieldLabel>
                <Input
                  id="disc-include-regex"
                  name="include_regex"
                  type="text"
                  className="font-mono text-xs"
                  placeholder="^acme/svc-"
                  spellCheck={false}
                />
              </Field>
              <Field>
                <FieldLabel htmlFor="disc-exclude-regex">Exclude Regex (optional)</FieldLabel>
                <Input
                  id="disc-exclude-regex"
                  name="exclude_regex"
                  type="text"
                  className="font-mono text-xs"
                  placeholder="-deprecated$"
                  spellCheck={false}
                />
              </Field>
            </div>

            <Field>
              <FieldLabel htmlFor="disc-sync-interval">Sync Interval (seconds)</FieldLabel>
              <Input
                id="disc-sync-interval"
                name="sync_interval_seconds"
                type="number"
                min={0}
                max={86400}
                defaultValue={3600}
                className="font-mono text-xs"
                required
              />
              <FieldDescription>0 = manual sync only, or 60–86400 seconds.</FieldDescription>
            </Field>

            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              <label className="inline-flex cursor-pointer items-center gap-2 rounded-sm border border-border bg-secondary px-2.5 py-2 text-xs text-foreground">
                <input
                  type="checkbox"
                  name="require_eidos_dir"
                  defaultChecked
                  className="accent-primary"
                />
                <span>Require <code className="mono">eidos/</code> dir</span>
              </label>
              <label className="inline-flex cursor-pointer items-center gap-2 rounded-sm border border-border bg-secondary px-2.5 py-2 text-xs text-foreground">
                <input
                  type="checkbox"
                  name="default_index_enabled"
                  defaultChecked
                  className="accent-primary"
                />
                <span>Enable indexing</span>
              </label>
              <label className="inline-flex cursor-pointer items-center gap-2 rounded-sm border border-border bg-secondary px-2.5 py-2 text-xs text-foreground">
                <input
                  type="checkbox"
                  name="auto_provision_webhook"
                  className="accent-primary"
                />
                <span>Auto-provision webhook</span>
              </label>
              <label className="inline-flex cursor-pointer items-center gap-2 rounded-sm border border-border bg-secondary px-2.5 py-2 text-xs text-foreground">
                <input
                  type="checkbox"
                  name="enabled"
                  defaultChecked
                  className="accent-primary"
                />
                <span>Enabled</span>
              </label>
            </div>
          </FieldGroup>

          <div className="mt-2 flex items-center justify-end gap-2">
            <Button type="button" variant="outline" size="sm" onClick={onClose}>
              Cancel
            </Button>
            <Button type="submit" variant="default" size="sm" disabled={busy}>
              {busy ? "Adding…" : "Add Discovery Source"}
            </Button>
          </div>
        </fetcher.Form>
      </SheetContent>
    </Sheet>
  );
}

function EditDiscoverySourceSheet({
  source,
  onSuccess,
  onClose,
}: {
  source: DiscoverySourceRecord;
  onSuccess: (message: string) => void;
  onClose: () => void;
}) {
  const fetcher = useFetcher<SettingsActionResult>();
  const busy = fetcher.state !== "idle";

  useEffect(() => {
    if (fetcher.state === "idle" && fetcher.data?.ok && fetcher.data.message) {
      onSuccess(fetcher.data.message);
      onClose();
    }
  }, [fetcher.state, fetcher.data, onSuccess, onClose]);

  return (
    <Sheet open onOpenChange={(open) => !open && onClose()}>
      <SheetContent className="overflow-y-auto sm:max-w-[520px]">
        <SheetHeader>
          <SheetTitle>Edit Discovery Source</SheetTitle>
          <SheetDescription>
            Update filters, credential env var names, webhook provisioning, or sync interval for{" "}
            <code className="mono">
              {source.forge}:{source.org_or_group}
            </code>
            . Clear any optional field to unset it.
          </SheetDescription>
        </SheetHeader>

        {fetcher.data?.error && (
          <Alert variant="danger" role="alert" className="mt-3">
            <AlertTriangle />
            <AlertDescription>{fetcher.data.error}</AlertDescription>
          </Alert>
        )}

        <fetcher.Form key={source.id} method="post" className="mt-4 flex flex-col gap-3.5">
          <input type="hidden" name="intent" value="update_discovery_source" />
          <input type="hidden" name="source_id" value={String(source.id)} />
          <FieldGroup>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <Field>
                <FieldLabel htmlFor="edit-disc-forge">Forge</FieldLabel>
                <Input
                  id="edit-disc-forge"
                  type="text"
                  className="font-mono text-xs"
                  value={source.forge}
                  disabled
                  readOnly
                />
              </Field>
              <Field>
                <FieldLabel htmlFor="edit-disc-org">
                  {source.forge === "github" ? "GitHub Org" : "GitLab Group Path"}
                </FieldLabel>
                <Input
                  id="edit-disc-org"
                  type="text"
                  className="font-mono text-xs"
                  value={source.org_or_group}
                  disabled
                  readOnly
                />
              </Field>
            </div>

            <Field>
              <FieldLabel htmlFor="edit-disc-api-base-url">API Base URL (optional)</FieldLabel>
              <Input
                id="edit-disc-api-base-url"
                name="api_base_url"
                type="url"
                className="font-mono text-xs"
                defaultValue={source.api_base_url ?? ""}
                placeholder={
                  source.forge === "github"
                    ? "https://api.github.com"
                    : "https://gitlab.com"
                }
                spellCheck={false}
              />
              <FieldDescription>
                Leave blank to reset to default github.com / gitlab.com endpoint.
              </FieldDescription>
            </Field>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <Field>
                <FieldLabel htmlFor="edit-disc-token-env">Token Env Var Name</FieldLabel>
                <Input
                  id="edit-disc-token-env"
                  name="token_env"
                  type="text"
                  className="font-mono text-xs"
                  defaultValue={source.token_env ?? ""}
                  placeholder={source.forge === "github" ? "GITHUB_TOKEN" : "GITLAB_TOKEN"}
                  spellCheck={false}
                />
              </Field>
              <Field>
                <FieldLabel htmlFor="edit-disc-webhook-env">Webhook Secret Env Var</FieldLabel>
                <Input
                  id="edit-disc-webhook-env"
                  name="webhook_secret_env"
                  type="text"
                  className="font-mono text-xs"
                  defaultValue={source.webhook_secret_env ?? ""}
                  placeholder={
                    source.forge === "github" ? "GITHUB_WEBHOOK_SECRET" : "GITLAB_WEBHOOK_TOKEN"
                  }
                  spellCheck={false}
                />
              </Field>
            </div>

            <Field>
              <FieldLabel htmlFor="edit-disc-topics">Topic Filter (optional, comma-separated)</FieldLabel>
              <Input
                id="edit-disc-topics"
                name="topic_filter"
                type="text"
                className="font-mono text-xs"
                defaultValue={source.topic_filter.join(", ")}
                placeholder="eidos, backend"
                spellCheck={false}
              />
            </Field>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <Field>
                <FieldLabel htmlFor="edit-disc-include-regex">Include Regex (optional)</FieldLabel>
                <Input
                  id="edit-disc-include-regex"
                  name="include_regex"
                  type="text"
                  className="font-mono text-xs"
                  defaultValue={source.include_regex ?? ""}
                  placeholder="^acme/svc-"
                  spellCheck={false}
                />
              </Field>
              <Field>
                <FieldLabel htmlFor="edit-disc-exclude-regex">Exclude Regex (optional)</FieldLabel>
                <Input
                  id="edit-disc-exclude-regex"
                  name="exclude_regex"
                  type="text"
                  className="font-mono text-xs"
                  defaultValue={source.exclude_regex ?? ""}
                  placeholder="-deprecated$"
                  spellCheck={false}
                />
              </Field>
            </div>

            <Field>
              <FieldLabel htmlFor="edit-disc-sync-interval">Sync Interval (seconds)</FieldLabel>
              <Input
                id="edit-disc-sync-interval"
                name="sync_interval_seconds"
                type="number"
                min={0}
                max={86400}
                defaultValue={source.sync_interval_seconds}
                className="font-mono text-xs"
                required
              />
              <FieldDescription>0 = manual sync only, or 60–86400 seconds.</FieldDescription>
            </Field>

            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              <label className="inline-flex cursor-pointer items-center gap-2 rounded-sm border border-border bg-secondary px-2.5 py-2 text-xs text-foreground">
                <input
                  type="checkbox"
                  name="require_eidos_dir"
                  defaultChecked={source.require_eidos_dir}
                  className="accent-primary"
                />
                <span>Require <code className="mono">eidos/</code> dir</span>
              </label>
              <label className="inline-flex cursor-pointer items-center gap-2 rounded-sm border border-border bg-secondary px-2.5 py-2 text-xs text-foreground">
                <input
                  type="checkbox"
                  name="default_index_enabled"
                  defaultChecked={source.default_index_enabled}
                  className="accent-primary"
                />
                <span>Enable indexing</span>
              </label>
              <label className="inline-flex cursor-pointer items-center gap-2 rounded-sm border border-border bg-secondary px-2.5 py-2 text-xs text-foreground">
                <input
                  type="checkbox"
                  name="auto_provision_webhook"
                  defaultChecked={source.auto_provision_webhook}
                  className="accent-primary"
                />
                <span>Auto-provision webhook</span>
              </label>
              <label className="inline-flex cursor-pointer items-center gap-2 rounded-sm border border-border bg-secondary px-2.5 py-2 text-xs text-foreground">
                <input
                  type="checkbox"
                  name="enabled"
                  defaultChecked={source.enabled}
                  className="accent-primary"
                />
                <span>Enabled</span>
              </label>
            </div>
          </FieldGroup>

          <div className="mt-2 flex items-center justify-end gap-2">
            <Button type="button" variant="outline" size="sm" onClick={onClose}>
              Cancel
            </Button>
            <Button type="submit" variant="default" size="sm" disabled={busy}>
              {busy ? "Saving…" : "Save Changes"}
            </Button>
          </div>
        </fetcher.Form>
      </SheetContent>
    </Sheet>
  );
}

export function discoveryStatusTone(
  source: DiscoverySourceRecord,
): { value: string; tone: "neutral" | "info" | "warning" | "success" | "danger"; label: string } {
  if (source.sync_requested_at) {
    return { value: "syncing", tone: "info", label: "sync queued" };
  }
  if (!source.enabled) {
    return { value: "paused", tone: "neutral", label: "paused" };
  }
  if (source.last_error) {
    return { value: "error", tone: "danger", label: "error" };
  }
  if (source.last_synced_at) {
    return { value: "synced", tone: "success", label: "synced" };
  }
  return { value: "pending", tone: "warning", label: "pending" };
}

export default function ServerSettingsPage({ loaderData }: Route.ComponentProps) {
  const {
    settings,
    audit,
    auditTotal,
    discoverySources = [],
    discoveryTotal = discoverySources.length,
    page,
    pageSize,
    filters,
    serverNowMs,
  } = loaderData;
  const { overview } = useOutletContext<ConsoleOutletContext>();
  const actionData = useActionData<SettingsActionResult>();
  const navigation = useNavigation();
  const actionFetcher = useFetcher<SettingsActionResult>();
  const [searchParams, setSearchParams] = useSearchParams();
  const [createOpen, setCreateOpen] = useState(false);
  const [editingSource, setEditingSource] = useState<DiscoverySourceRecord | null>(null);
  const [dismissedActionData, setDismissedActionData] = useState<SettingsActionResult | undefined>(undefined);
  const [banner, setBanner] = useState<{
    tab: "settings" | "discovery";
    kind: "success" | "danger";
    text: string;
  } | null>(null);
  const settingsHeadingId = useId();
  const auditHeadingId = useId();
  const discoveryHeadingId = useId();

  const activeTab: "settings" | "discovery" =
    searchParams.get("tab") === "discovery" ? "discovery" : "settings";
  const saving = navigation.state === "submitting";
  const totalPages = Math.max(1, Math.ceil(auditTotal / pageSize));
  const hasFilters = Boolean(filters.actor || filters.action || filters.targetType);

  useEffect(() => {
    if (actionFetcher.state === "idle" && actionFetcher.data) {
      const targetTab: "settings" | "discovery" =
        !actionFetcher.data.intent || actionFetcher.data.intent === "save_settings"
          ? "settings"
          : "discovery";
      if (actionFetcher.data.error) {
        setBanner({ tab: targetTab, kind: "danger", text: actionFetcher.data.error });
      } else if (actionFetcher.data.message) {
        setBanner({ tab: targetTab, kind: "success", text: actionFetcher.data.message });
      }
    }
  }, [actionFetcher.state, actionFetcher.data]);

  const switchTab = (tab: "settings" | "discovery") => {
    setBanner(null);
    setDismissedActionData(actionData);
    const next = new URLSearchParams(searchParams);
    if (tab === "discovery") {
      next.set("tab", "discovery");
    } else {
      next.delete("tab");
    }
    setSearchParams(next);
  };

  const activeActionData =
    actionData && actionData !== dismissedActionData
      ? (!actionData.intent || actionData.intent === "save_settings") === (activeTab === "settings")
        ? actionData
        : undefined
      : undefined;
  const visibleBanner = banner && banner.tab === activeTab ? banner : null;
  const successFeedback =
    visibleBanner?.kind === "success" ? visibleBanner.text : activeActionData?.message;
  const errorFeedback =
    visibleBanner?.kind === "danger" ? visibleBanner.text : activeActionData?.error;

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
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="m-0 text-[21px] font-semibold tracking-[-0.02em] text-foreground">
            Server Settings &amp; Audit Log
          </h1>
          <p className="m-0 mt-1 text-[13px] text-ink-secondary">
            Global snapshot/embedding defaults, Org/Group auto-discovery, RustFS &amp;{" "}
            <code className="mono">svc-embed</code> health diagnostics, and audit events.
          </p>
        </div>

        <div
          role="tablist"
          aria-label="Settings sections"
          className="inline-flex items-center gap-1 rounded-sm border border-border bg-secondary p-1"
        >
          <Button
            id="settings-tab-general"
            type="button"
            role="tab"
            aria-selected={activeTab === "settings"}
            variant={activeTab === "settings" ? "default" : "ghost"}
            size="sm"
            onClick={() => switchTab("settings")}
          >
            <Settings />
            Settings &amp; Audit
          </Button>
          <Button
            id="settings-tab-discovery"
            type="button"
            role="tab"
            aria-selected={activeTab === "discovery"}
            variant={activeTab === "discovery" ? "default" : "ghost"}
            size="sm"
            onClick={() => switchTab("discovery")}
          >
            <Radar />
            Discovery Sources ({formatNumber(discoveryTotal)})
          </Button>
        </div>
      </div>

      {successFeedback && (
        <Alert id="settings-feedback" variant="success" role="status">
          <CheckCircle2 />
          <AlertDescription>{successFeedback}</AlertDescription>
        </Alert>
      )}
      {errorFeedback && (
        <Alert id="settings-error" variant="danger" role="alert">
          <AlertTriangle />
          <AlertDescription>{errorFeedback}</AlertDescription>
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

      {activeTab === "settings" ? (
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
              <input type="hidden" name="intent" value="save_settings" />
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
      ) : (
        <Card>
          <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2">
            <div>
              <CardTitle id={discoveryHeadingId}>
                <Radar />
                Discovery Sources ({formatNumber(discoveryTotal)})
              </CardTitle>
              <CardDescription>
                Periodically enumerate GitHub Orgs and GitLab Groups under PostgreSQL leader
                election. Only environment variable credential references are stored.
              </CardDescription>
            </div>
            <Button
              id="add-discovery-source-btn"
              type="button"
              variant="default"
              size="sm"
              onClick={() => setCreateOpen(true)}
            >
              <Plus />
              Add Source
            </Button>
          </CardHeader>

          <TableContainer tabIndex={0} role="region" aria-labelledby={discoveryHeadingId}>
            {discoverySources.length === 0 ? (
              <Empty>
                <EmptyDescription>
                  No GitHub Organization or GitLab Group discovery sources configured yet.
                </EmptyDescription>
              </Empty>
            ) : (
              <Table>
                <TableHeader>
                  <TableRow className="hover:bg-transparent">
                    <TableHead>Source</TableHead>
                    <TableHead>Status</TableHead>
                    <TableHead>Filters &amp; Auth Ref</TableHead>
                    <TableHead>Last Sync Counts</TableHead>
                    <TableHead>Interval</TableHead>
                    <TableHead>Sync Schedule</TableHead>
                    <TableHead className="text-right">Actions</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {discoverySources.map((src) => {
                    const status = discoveryStatusTone(src);
                    const regexSummary = [
                      src.include_regex ? `+/${src.include_regex}/` : "",
                      src.exclude_regex ? `-/${src.exclude_regex}/` : "",
                    ]
                      .filter(Boolean)
                      .join(" ");
                    return (
                      <TableRow key={src.id}>
                        <TableCell>
                          <div className="flex flex-col gap-0.5">
                            <span className="mono text-xs font-semibold text-foreground">
                              {src.org_or_group}
                            </span>
                            {src.api_base_url && (
                              <span
                                className="mono max-w-[220px] truncate text-[11px] text-muted-foreground"
                                title={src.api_base_url}
                              >
                                {src.api_base_url}
                              </span>
                            )}
                            <div className="flex flex-wrap items-center gap-1">
                              <Badge variant="neutral">{src.forge}</Badge>
                              <Badge variant={src.default_index_enabled ? "info" : "neutral"}>
                                {src.default_index_enabled ? "index: on" : "index: off"}
                              </Badge>
                              {src.auto_provision_webhook && (
                                <Badge variant="info">webhooks</Badge>
                              )}
                            </div>
                          </div>
                        </TableCell>
                        <TableCell>
                          <div className="flex flex-col gap-1">
                            <StatusBadge
                              value={status.value}
                              tone={status.tone}
                              label={status.label}
                            />
                            {src.last_error && (
                              <span
                                className="max-w-[220px] truncate text-[11px] text-destructive"
                                title={src.last_error}
                              >
                                {src.last_error}
                              </span>
                            )}
                          </div>
                        </TableCell>
                        <TableCell>
                          <div className="flex flex-col gap-0.5 text-[11.5px] text-ink-secondary">
                            <span className="mono">
                              auth: {src.token_env ?? "public"}
                              {src.require_eidos_dir ? " · eidos/" : ""}
                            </span>
                            {src.webhook_secret_env && (
                              <span className="mono">webhook: {src.webhook_secret_env}</span>
                            )}
                            {src.topic_filter.length > 0 && (
                              <span className="mono">
                                topics: {src.topic_filter.join(", ")}
                              </span>
                            )}
                            {regexSummary && (
                              <span
                                className="mono max-w-[200px] truncate"
                                title={regexSummary}
                              >
                                {regexSummary}
                              </span>
                            )}
                          </div>
                        </TableCell>
                        <TableCell className="mono text-xs">
                          <div className="flex flex-wrap gap-1.5">
                            <span>{formatNumber(src.last_discovered_count)} found</span>
                            <span className="text-muted-foreground">·</span>
                            <span>{formatNumber(src.last_registered_count)} added</span>
                            <span className="text-muted-foreground">·</span>
                            <span>{formatNumber(src.last_disabled_count)} disabled</span>
                          </div>
                        </TableCell>
                        <TableCell className="mono text-xs text-muted-foreground">
                          {src.sync_interval_seconds === 0
                            ? "manual"
                            : `${src.sync_interval_seconds}s`}
                        </TableCell>
                        <TableCell className="mono text-xs text-muted-foreground">
                          <div className="flex flex-col gap-0.5">
                            <span>
                              last:{" "}
                              {src.last_synced_at
                                ? formatRelativeAge(src.last_synced_at, serverNowMs)
                                : "never"}
                            </span>
                            <span className="text-[11px]">
                              next:{" "}
                              {src.next_sync_at
                                ? formatRelativeAge(src.next_sync_at, serverNowMs)
                                : "manual"}
                            </span>
                          </div>
                        </TableCell>
                        <TableCell className="text-right">
                          <div className="inline-flex items-center justify-end gap-1.5">
                            <Button
                              id={`edit-discovery-${src.id}-btn`}
                              type="button"
                              variant="ghost"
                              size="icon-sm"
                              aria-label={`Edit discovery source ${src.org_or_group}`}
                              onClick={() => setEditingSource(src)}
                            >
                              <Pencil />
                            </Button>
                            <Button
                              id={`sync-discovery-${src.id}-btn`}
                              type="button"
                              variant="outline"
                              size="sm"
                              disabled={actionFetcher.state !== "idle"}
                              onClick={() => {
                                const fd = new FormData();
                                fd.set("intent", "sync_discovery_source");
                                fd.set("source_id", String(src.id));
                                actionFetcher.submit(fd, { method: "post" });
                              }}
                            >
                              <RefreshCw />
                              Sync Now
                            </Button>
                            <Button
                              id={`toggle-discovery-${src.id}-btn`}
                              type="button"
                              variant="ghost"
                              size="sm"
                              disabled={actionFetcher.state !== "idle"}
                              onClick={() => {
                                const fd = new FormData();
                                fd.set("intent", "toggle_discovery_source");
                                fd.set("source_id", String(src.id));
                                fd.set("enabled", src.enabled ? "false" : "true");
                                actionFetcher.submit(fd, { method: "post" });
                              }}
                            >
                              {src.enabled ? "Pause" : "Resume"}
                            </Button>
                            <ConfirmActionButton
                              id={`delete-discovery-${src.id}-btn`}
                              triggerAriaLabel={`Delete discovery source ${src.org_or_group}`}
                              triggerIcon={<Trash2 />}
                              variant="ghost"
                              size="icon-sm"
                              dialogTitle={`Delete discovery source ${src.org_or_group}?`}
                              dialogDescription="Removes this discovery source configuration. Previously discovered repositories, snapshots, and audit records are preserved."
                              confirmLabel="Delete Source"
                              onConfirm={() => {
                                const fd = new FormData();
                                fd.set("intent", "delete_discovery_source");
                                fd.set("source_id", String(src.id));
                                actionFetcher.submit(fd, { method: "post" });
                              }}
                            />
                          </div>
                        </TableCell>
                      </TableRow>
                    );
                  })}
                </TableBody>
              </Table>
            )}
          </TableContainer>
        </Card>
      )}

      {createOpen && (
        <CreateDiscoverySourceSheet
          onSuccess={(msg) => setBanner({ tab: "discovery", kind: "success", text: msg })}
          onClose={() => setCreateOpen(false)}
        />
      )}

      {editingSource && (
        <EditDiscoverySourceSheet
          source={editingSource}
          onSuccess={(msg) => setBanner({ tab: "discovery", kind: "success", text: msg })}
          onClose={() => setEditingSource(null)}
        />
      )}
    </>
  );
}
