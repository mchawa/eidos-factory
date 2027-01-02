import {
  AlertTriangle,
  CheckCircle2,
  Cpu,
  Database,
  HardDrive,
  KeyRound,
  Pencil,
  Plus,
  Radar,
  RefreshCw,
  ScrollText,
  Settings,
  Trash2,
} from "lucide-react";
import { useCallback, useEffect, useId, useRef, useState } from "react";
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
import { ConsoleRouteErrorBoundary } from "~/components/ConsoleErrorPanel";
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
  SheetBody,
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
import { assertSameOriginMutation, requireAdminSession } from "~/lib/session.server";
import type {
  CredentialAuthKind,
  CredentialForge,
  DiscoveryForge,
  DiscoverySourceRecord,
  ForgeCredentialRecord,
} from "~/lib/types";
import {
  parseIntStrict,
  parseTopicFilterInput,
  validateCredentialName,
  validateDiscoveryApiBaseUrl,
  validateDiscoveryRegex,
  validateEnvVarRef,
  validateOrgOrGroup,
  validatePublicApiUrl,
  validateSecretFileRef,
} from "~/lib/validation";

const AUDIT_PAGE_SIZE = 50;

export { ConsoleRouteErrorBoundary as ErrorBoundary };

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
      "Configure global remote index server settings, reusable forge credential profiles, GitHub/GitLab auto-discovery sources, RustFS/S3 & svc-embed health, and review append-only audit events.",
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
    let credentialsError: string | null = null;
    const [settings, auditPage, discoveryPage, credentialsPage] = await Promise.all([
      client.getSettings(),
      client.listAuditEvents({
        actor: actor || undefined,
        action: actionFilter || undefined,
        targetType: targetType || undefined,
        limit: AUDIT_PAGE_SIZE,
        offset,
      }),
      client.listDiscoverySources({ limit: 200, offset: 0 }),
      client.listCredentials({ limit: 500, offset: 0 }).catch((err) => {
        rethrowIfAuthError(err, request);
        credentialsError =
          err instanceof ApiIndexError
            ? err.message
            : "Failed to load forge credential profiles.";
        return { items: [] as ForgeCredentialRecord[], total: 0, limit: 500, offset: 0 };
      }),
    ]);

    return {
      settings,
      audit: auditPage.items,
      auditTotal: auditPage.total,
      discoverySources: discoveryPage.items,
      discoveryTotal: discoveryPage.total,
      credentials: credentialsPage.items,
      credentialsTotal: credentialsPage.total,
      credentialsError,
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

function parseCredentialPayload(
  formData: FormData,
  { isEdit }: { isEdit: boolean },
):
  | {
      ok: true;
      name: string;
      forge?: CredentialForge;
      auth_kind: CredentialAuthKind;
      api_base_url: string | null;
      token_env: string | null;
      github_app_id: number | null;
      github_app_installation_id: number | null;
      github_app_private_key_env: string | null;
      github_app_private_key_file: string | null;
    }
  | { ok: false; error: string } {
  const nameRes = validateCredentialName(String(formData.get("name") ?? ""));
  if (!nameRes.ok) {
    return { ok: false, error: nameRes.error };
  }
  const rawForge = String(formData.get("forge") ?? "").trim().toLowerCase();
  if (!isEdit && rawForge !== "github" && rawForge !== "gitlab") {
    return { ok: false, error: "Credential forge must be 'github' or 'gitlab'." };
  }
  const rawAuthKind = String(formData.get("auth_kind") ?? "").trim().toLowerCase();
  if (rawAuthKind !== "pat" && rawAuthKind !== "github_app") {
    return { ok: false, error: "Authentication kind must be 'pat' or 'github_app'." };
  }
  const authKind: CredentialAuthKind = rawAuthKind;
  if (rawForge === "gitlab" && authKind === "github_app") {
    return { ok: false, error: "GitHub App authentication is only supported for forge='github'." };
  }
  const apiBaseRes = validateDiscoveryApiBaseUrl(String(formData.get("api_base_url") ?? ""));
  if (!apiBaseRes.ok) {
    return { ok: false, error: apiBaseRes.error };
  }
  if (authKind === "pat") {
    const tokenEnvRes = validateEnvVarRef(String(formData.get("token_env") ?? ""), "token_env");
    if (!tokenEnvRes.ok) {
      return { ok: false, error: tokenEnvRes.error };
    }
    if (!tokenEnvRes.value) {
      return { ok: false, error: "token_env is required when auth_kind is 'pat'." };
    }
    return {
      ok: true,
      name: nameRes.value,
      ...(isEdit ? {} : { forge: rawForge as CredentialForge }),
      auth_kind: "pat",
      api_base_url: apiBaseRes.value,
      token_env: tokenEnvRes.value,
      github_app_id: null,
      github_app_installation_id: null,
      github_app_private_key_env: null,
      github_app_private_key_file: null,
    };
  }
  const appId = parseIntStrict(formData.get("github_app_id"), {
    min: 1,
    max: Number.MAX_SAFE_INTEGER,
  });
  if (appId === null) {
    return { ok: false, error: "github_app_id must be a positive integer." };
  }
  const installId = parseIntStrict(formData.get("github_app_installation_id"), {
    min: 1,
    max: Number.MAX_SAFE_INTEGER,
  });
  if (installId === null) {
    return { ok: false, error: "github_app_installation_id must be a positive integer." };
  }
  const keySource = String(formData.get("key_source") ?? "").trim().toLowerCase();
  const rawKeyEnv = keySource === "file" ? "" : String(formData.get("github_app_private_key_env") ?? "");
  const rawKeyFile = keySource === "env" ? "" : String(formData.get("github_app_private_key_file") ?? "");
  const keyEnvRes = validateEnvVarRef(rawKeyEnv, "github_app_private_key_env");
  if (!keyEnvRes.ok) {
    return { ok: false, error: keyEnvRes.error };
  }
  const keyFileRes = validateSecretFileRef(rawKeyFile, "github_app_private_key_file");
  if (!keyFileRes.ok) {
    return { ok: false, error: keyFileRes.error };
  }
  if (Boolean(keyEnvRes.value) === Boolean(keyFileRes.value)) {
    return {
      ok: false,
      error: "Specify exactly one of github_app_private_key_env or github_app_private_key_file.",
    };
  }
  return {
    ok: true,
    name: nameRes.value,
    ...(isEdit ? {} : { forge: rawForge as CredentialForge }),
    auth_kind: "github_app",
    api_base_url: apiBaseRes.value,
    token_env: null,
    github_app_id: appId,
    github_app_installation_id: installId,
    github_app_private_key_env: keyEnvRes.value,
    github_app_private_key_file: keyFileRes.value,
  };
}

export async function action({ request }: Route.ActionArgs) {
  assertSameOriginMutation(request);
  const session = requireAdminSession(request);
  const formData = await request.formData();
  const rawIntent = formData.get("intent");
  const intent = rawIntent === null ? "save_settings" : String(rawIntent).trim();

  const client = createApiIndexClient({
    apiToken: session.token,
    actor: session.actor,
  });

  if (intent === "create_credential") {
    const parsed = parseCredentialPayload(formData, { isEdit: false });
    if (!parsed.ok) {
      return Response.json({ error: parsed.error, intent }, { status: 400 });
    }
    try {
      const created = await client.createCredential({
        name: parsed.name,
        forge: parsed.forge!,
        auth_kind: parsed.auth_kind,
        api_base_url: parsed.api_base_url,
        token_env: parsed.token_env,
        github_app_id: parsed.github_app_id,
        github_app_installation_id: parsed.github_app_installation_id,
        github_app_private_key_env: parsed.github_app_private_key_env,
        github_app_private_key_file: parsed.github_app_private_key_file,
      });
      return {
        ok: true,
        intent,
        message: `Created credential profile '${created.name}'.`,
      } satisfies SettingsActionResult;
    } catch (err) {
      rethrowIfAuthError(err, request);
      const message = err instanceof ApiIndexError ? err.message : "Failed to create credential profile.";
      return Response.json(
        { error: message, intent },
        { status: err instanceof ApiIndexError ? err.status : 500 },
      );
    }
  }

  if (intent === "update_credential") {
    const credentialId = parseIntStrict(formData.get("credential_id"), { min: 1 });
    if (credentialId === null) {
      return Response.json({ error: "Invalid credential profile ID.", intent }, { status: 400 });
    }
    const parsed = parseCredentialPayload(formData, { isEdit: true });
    if (!parsed.ok) {
      return Response.json({ error: parsed.error, intent }, { status: 400 });
    }
    try {
      const updated = await client.updateCredential(credentialId, {
        name: parsed.name,
        auth_kind: parsed.auth_kind,
        api_base_url: parsed.api_base_url,
        token_env: parsed.token_env,
        github_app_id: parsed.github_app_id,
        github_app_installation_id: parsed.github_app_installation_id,
        github_app_private_key_env: parsed.github_app_private_key_env,
        github_app_private_key_file: parsed.github_app_private_key_file,
      });
      return {
        ok: true,
        intent,
        message: `Updated credential profile '${updated.name}'.`,
      } satisfies SettingsActionResult;
    } catch (err) {
      rethrowIfAuthError(err, request);
      const message = err instanceof ApiIndexError ? err.message : "Failed to update credential profile.";
      return Response.json(
        { error: message, intent },
        { status: err instanceof ApiIndexError ? err.status : 500 },
      );
    }
  }

  if (intent === "delete_credential") {
    const credentialId = parseIntStrict(formData.get("credential_id"), { min: 1 });
    if (credentialId === null) {
      return Response.json({ error: "Invalid credential profile ID.", intent }, { status: 400 });
    }
    try {
      await client.deleteCredential(credentialId);
      return {
        ok: true,
        intent,
        message: `Deleted credential profile #${credentialId}.`,
      } satisfies SettingsActionResult;
    } catch (err) {
      rethrowIfAuthError(err, request);
      const message = err instanceof ApiIndexError ? err.message : "Failed to delete credential profile.";
      return Response.json(
        { error: message, intent },
        { status: err instanceof ApiIndexError ? err.status : 500 },
      );
    }
  }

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
    const hasAuthMode = formData.has("auth_mode");
    const authMode = String(formData.get("auth_mode") ?? "").trim().toLowerCase();
    let credentialProfileId: number | null = null;
    let tokenEnvValue: string | null = null;
    if (hasAuthMode) {
      if (authMode === "profile") {
        credentialProfileId = parseIntStrict(formData.get("credential_profile_id"), {
          min: 1,
          max: Number.MAX_SAFE_INTEGER,
        });
        if (credentialProfileId === null) {
          return Response.json(
            { error: "Select a credential profile matching this forge.", intent },
            { status: 400 },
          );
        }
      } else if (authMode === "pat") {
        const tokenEnvRes = validateEnvVarRef(String(formData.get("token_env") ?? ""), "token_env");
        if (!tokenEnvRes.ok) {
          return Response.json({ error: tokenEnvRes.error, intent }, { status: 400 });
        }
        tokenEnvValue = tokenEnvRes.value;
      } else if (authMode !== "none") {
        return Response.json({ error: "Invalid authentication mode.", intent }, { status: 400 });
      }
    } else {
      const tokenEnvRes = validateEnvVarRef(String(formData.get("token_env") ?? ""), "token_env");
      if (!tokenEnvRes.ok) {
        return Response.json({ error: tokenEnvRes.error, intent }, { status: 400 });
      }
      tokenEnvValue = tokenEnvRes.value;
      const rawProfile = String(formData.get("credential_profile_id") ?? "").trim();
      if (rawProfile) {
        credentialProfileId = parseIntStrict(rawProfile, { min: 1, max: Number.MAX_SAFE_INTEGER });
        if (credentialProfileId === null) {
          return Response.json({ error: "Invalid credential_profile_id.", intent }, { status: 400 });
        }
      }
    }
    const webhookTokenEnvRes = validateEnvVarRef(
      String(formData.get("webhook_token_env") ?? ""),
      "webhook_token_env",
    );
    if (!webhookTokenEnvRes.ok) {
      return Response.json({ error: webhookTokenEnvRes.error, intent }, { status: 400 });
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
        credential_profile_id: credentialProfileId,
        token_env: tokenEnvValue,
        ...(formData.has("webhook_token_env") ? { webhook_token_env: webhookTokenEnvRes.value } : {}),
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
    const hasAuthMode = formData.has("auth_mode");
    const authMode = String(formData.get("auth_mode") ?? "").trim().toLowerCase();
    let credentialProfileId: number | null = null;
    let tokenEnvValue: string | null = null;
    let includeProfileField = false;
    let includeTokenField = false;
    if (hasAuthMode) {
      includeProfileField = true;
      includeTokenField = true;
      if (authMode === "profile") {
        credentialProfileId = parseIntStrict(formData.get("credential_profile_id"), {
          min: 1,
          max: Number.MAX_SAFE_INTEGER,
        });
        if (credentialProfileId === null) {
          return Response.json(
            { error: "Select a credential profile matching this forge.", intent },
            { status: 400 },
          );
        }
      } else if (authMode === "pat") {
        const tokenEnvRes = validateEnvVarRef(String(formData.get("token_env") ?? ""), "token_env");
        if (!tokenEnvRes.ok) {
          return Response.json({ error: tokenEnvRes.error, intent }, { status: 400 });
        }
        tokenEnvValue = tokenEnvRes.value;
      } else if (authMode !== "none") {
        return Response.json({ error: "Invalid authentication mode.", intent }, { status: 400 });
      }
    } else {
      includeTokenField = true;
      const tokenEnvRes = validateEnvVarRef(String(formData.get("token_env") ?? ""), "token_env");
      if (!tokenEnvRes.ok) {
        return Response.json({ error: tokenEnvRes.error, intent }, { status: 400 });
      }
      tokenEnvValue = tokenEnvRes.value;
      if (formData.has("credential_profile_id")) {
        includeProfileField = true;
        const rawProfile = String(formData.get("credential_profile_id") ?? "").trim();
        if (rawProfile) {
          credentialProfileId = parseIntStrict(rawProfile, { min: 1, max: Number.MAX_SAFE_INTEGER });
          if (credentialProfileId === null) {
            return Response.json({ error: "Invalid credential_profile_id.", intent }, { status: 400 });
          }
        }
      }
    }
    const webhookTokenEnvRes = validateEnvVarRef(
      String(formData.get("webhook_token_env") ?? ""),
      "webhook_token_env",
    );
    if (!webhookTokenEnvRes.ok) {
      return Response.json({ error: webhookTokenEnvRes.error, intent }, { status: 400 });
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
        ...(includeProfileField ? { credential_profile_id: credentialProfileId } : {}),
        ...(includeTokenField ? { token_env: tokenEnvValue } : {}),
        ...(formData.has("webhook_token_env") ? { webhook_token_env: webhookTokenEnvRes.value } : {}),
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

function CreateCredentialSheet({
  onSuccess,
  onClose,
}: {
  onSuccess: (message: string) => void;
  onClose: () => void;
}) {
  const fetcher = useFetcher<SettingsActionResult>();
  const [forge, setForge] = useState<CredentialForge>("github");
  const [authKind, setAuthKind] = useState<CredentialAuthKind>("github_app");
  const [keySource, setKeySource] = useState<"env" | "file">("env");
  const busy = fetcher.state !== "idle";

  useEffect(() => {
    if (fetcher.state === "idle" && fetcher.data?.ok && fetcher.data.message) {
      onSuccess(fetcher.data.message);
      onClose();
    }
  }, [fetcher.state, fetcher.data, onSuccess, onClose]);

  return (
    <Sheet open onOpenChange={(open) => !open && onClose()}>
      <SheetContent className="sm:max-w-[520px]" closeLabel="Close add credential profile drawer">
        <SheetHeader>
          <SheetTitle>Add Credential Profile</SheetTitle>
          <SheetDescription>
            Store reusable PAT env-var references or GitHub App credentials once and attach them to
            repositories and discovery sources. Raw tokens and PEM keys are never accepted.
          </SheetDescription>
        </SheetHeader>

        <SheetBody>
          {fetcher.data?.error && (
            <Alert variant="danger" role="alert">
              <AlertTriangle aria-hidden="true" />
              <AlertDescription>{fetcher.data.error}</AlertDescription>
            </Alert>
          )}

          <fetcher.Form method="post" className="flex flex-col gap-3.5">
          <input type="hidden" name="intent" value="create_credential" />
          <FieldGroup>
            <Field>
              <FieldLabel htmlFor="cred-name">Profile Name</FieldLabel>
              <Input
                id="cred-name"
                name="name"
                type="text"
                className="font-mono text-xs"
                placeholder="acme-github-app"
                spellCheck={false}
                required
              />
            </Field>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <Field>
                <FieldLabel htmlFor="cred-forge">Forge</FieldLabel>
                <NativeSelect
                  id="cred-forge"
                  name="forge"
                  value={forge}
                  onChange={(e) => {
                    const next = e.target.value as CredentialForge;
                    setForge(next);
                    if (next === "gitlab") {
                      setAuthKind("pat");
                    }
                  }}
                >
                  <option value="github">GitHub</option>
                  <option value="gitlab">GitLab</option>
                </NativeSelect>
              </Field>
              <Field>
                <FieldLabel htmlFor="cred-auth-kind">Auth Type</FieldLabel>
                <NativeSelect
                  id="cred-auth-kind"
                  name="auth_kind"
                  value={authKind}
                  onChange={(e) => setAuthKind(e.target.value as CredentialAuthKind)}
                >
                  <option value="pat">PAT (env var ref)</option>
                  {forge === "github" && <option value="github_app">GitHub App</option>}
                </NativeSelect>
              </Field>
            </div>
            <Field>
              <FieldLabel htmlFor="cred-api-base-url">API Base URL (optional)</FieldLabel>
              <Input
                id="cred-api-base-url"
                name="api_base_url"
                type="url"
                className="font-mono text-xs"
                placeholder={forge === "github" ? "https://api.github.com" : "https://gitlab.com"}
                spellCheck={false}
              />
            </Field>

            {authKind === "pat" ? (
              <Field>
                <FieldLabel htmlFor="cred-token-env">Token Env Var Name</FieldLabel>
                <Input
                  id="cred-token-env"
                  name="token_env"
                  type="text"
                  className="font-mono text-xs"
                  placeholder={forge === "github" ? "GITHUB_TOKEN" : "GITLAB_TOKEN"}
                  spellCheck={false}
                  required
                />
              </Field>
            ) : (
              <div className="flex flex-col gap-3 rounded-sm border border-border bg-secondary/40 p-3">
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <Field>
                    <FieldLabel htmlFor="cred-app-id">GitHub App ID</FieldLabel>
                    <Input
                      id="cred-app-id"
                      name="github_app_id"
                      type="number"
                      min={1}
                      className="font-mono text-xs"
                      required
                    />
                  </Field>
                  <Field>
                    <FieldLabel htmlFor="cred-inst-id">Installation ID</FieldLabel>
                    <Input
                      id="cred-inst-id"
                      name="github_app_installation_id"
                      type="number"
                      min={1}
                      className="font-mono text-xs"
                      required
                    />
                  </Field>
                </div>
                <Field>
                  <FieldLabel htmlFor="cred-key-source">Private Key Source</FieldLabel>
                  <NativeSelect
                    id="cred-key-source"
                    name="key_source"
                    value={keySource}
                    onChange={(e) => setKeySource(e.target.value as "env" | "file")}
                  >
                    <option value="env">Environment variable (PEM)</option>
                    <option value="file">Mounted secret file path</option>
                  </NativeSelect>
                </Field>
                {keySource === "env" ? (
                  <Field>
                    <FieldLabel htmlFor="cred-key-env">Private Key Env Var</FieldLabel>
                    <Input
                      id="cred-key-env"
                      name="github_app_private_key_env"
                      type="text"
                      className="font-mono text-xs"
                      placeholder="GITHUB_APP_PRIVATE_KEY"
                      spellCheck={false}
                      required
                    />
                  </Field>
                ) : (
                  <Field>
                    <FieldLabel htmlFor="cred-key-file">Private Key Secret File Path</FieldLabel>
                    <Input
                      id="cred-key-file"
                      name="github_app_private_key_file"
                      type="text"
                      className="font-mono text-xs"
                      placeholder="/run/secrets/eidos-factory/github-app.pem"
                      spellCheck={false}
                      required
                    />
                  </Field>
                )}
              </div>
            )}
          </FieldGroup>

          <div className="mt-2 flex items-center justify-end gap-2 border-t border-border pt-3">
            <Button type="button" variant="outline" size="sm" onClick={onClose}>
              Cancel
            </Button>
            <Button type="submit" variant="default" size="sm" disabled={busy}>
              {busy ? "Creating…" : "Create Profile"}
            </Button>
          </div>
          </fetcher.Form>
        </SheetBody>
      </SheetContent>
    </Sheet>
  );
}

function EditCredentialSheet({
  credential,
  onSuccess,
  onClose,
}: {
  credential: ForgeCredentialRecord;
  onSuccess: (message: string) => void;
  onClose: () => void;
}) {
  const fetcher = useFetcher<SettingsActionResult>();
  const [authKind, setAuthKind] = useState<CredentialAuthKind>(credential.auth_kind);
  const [keySource, setKeySource] = useState<"env" | "file">(
    credential.github_app_private_key_file ? "file" : "env",
  );
  const busy = fetcher.state !== "idle";

  useEffect(() => {
    if (fetcher.state === "idle" && fetcher.data?.ok && fetcher.data.message) {
      onSuccess(fetcher.data.message);
      onClose();
    }
  }, [fetcher.state, fetcher.data, onSuccess, onClose]);

  return (
    <Sheet open onOpenChange={(open) => !open && onClose()}>
      <SheetContent className="sm:max-w-[520px]" closeLabel="Close edit credential profile drawer">
        <SheetHeader>
          <SheetTitle>Edit Credential Profile</SheetTitle>
          <SheetDescription>
            Update secret references or API base URL for{" "}
            <code className="mono">{credential.name}</code> ({credential.forge}). Forge cannot be
            changed after creation.
          </SheetDescription>
        </SheetHeader>

        <SheetBody>
          {fetcher.data?.error && (
            <Alert variant="danger" role="alert">
              <AlertTriangle aria-hidden="true" />
              <AlertDescription>{fetcher.data.error}</AlertDescription>
            </Alert>
          )}

          <fetcher.Form key={credential.id} method="post" className="flex flex-col gap-3.5">
          <input type="hidden" name="intent" value="update_credential" />
          <input type="hidden" name="credential_id" value={String(credential.id)} />
          <input type="hidden" name="forge" value={credential.forge} />
          <FieldGroup>
            <Field>
              <FieldLabel htmlFor="edit-cred-name">Profile Name</FieldLabel>
              <Input
                id="edit-cred-name"
                name="name"
                type="text"
                className="font-mono text-xs"
                defaultValue={credential.name}
                spellCheck={false}
                required
              />
            </Field>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <Field>
                <FieldLabel htmlFor="edit-cred-forge">Forge</FieldLabel>
                <Input
                  id="edit-cred-forge"
                  type="text"
                  className="font-mono text-xs"
                  value={credential.forge}
                  disabled
                  readOnly
                />
              </Field>
              <Field>
                <FieldLabel htmlFor="edit-cred-auth-kind">Auth Type</FieldLabel>
                <NativeSelect
                  id="edit-cred-auth-kind"
                  name="auth_kind"
                  value={authKind}
                  onChange={(e) => setAuthKind(e.target.value as CredentialAuthKind)}
                >
                  <option value="pat">PAT (env var ref)</option>
                  {credential.forge === "github" && <option value="github_app">GitHub App</option>}
                </NativeSelect>
              </Field>
            </div>
            <Field>
              <FieldLabel htmlFor="edit-cred-api-base-url">API Base URL (optional)</FieldLabel>
              <Input
                id="edit-cred-api-base-url"
                name="api_base_url"
                type="url"
                className="font-mono text-xs"
                defaultValue={credential.api_base_url ?? ""}
                spellCheck={false}
              />
            </Field>

            {authKind === "pat" ? (
              <Field>
                <FieldLabel htmlFor="edit-cred-token-env">Token Env Var Name</FieldLabel>
                <Input
                  id="edit-cred-token-env"
                  name="token_env"
                  type="text"
                  className="font-mono text-xs"
                  defaultValue={credential.token_env ?? ""}
                  spellCheck={false}
                  required
                />
              </Field>
            ) : (
              <div className="flex flex-col gap-3 rounded-sm border border-border bg-secondary/40 p-3">
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <Field>
                    <FieldLabel htmlFor="edit-cred-app-id">GitHub App ID</FieldLabel>
                    <Input
                      id="edit-cred-app-id"
                      name="github_app_id"
                      type="number"
                      min={1}
                      className="font-mono text-xs"
                      defaultValue={credential.github_app_id ?? ""}
                      required
                    />
                  </Field>
                  <Field>
                    <FieldLabel htmlFor="edit-cred-inst-id">Installation ID</FieldLabel>
                    <Input
                      id="edit-cred-inst-id"
                      name="github_app_installation_id"
                      type="number"
                      min={1}
                      className="font-mono text-xs"
                      defaultValue={credential.github_app_installation_id ?? ""}
                      required
                    />
                  </Field>
                </div>
                <Field>
                  <FieldLabel htmlFor="edit-cred-key-source">Private Key Source</FieldLabel>
                  <NativeSelect
                    id="edit-cred-key-source"
                    name="key_source"
                    value={keySource}
                    onChange={(e) => setKeySource(e.target.value as "env" | "file")}
                  >
                    <option value="env">Environment variable (PEM)</option>
                    <option value="file">Mounted secret file path</option>
                  </NativeSelect>
                </Field>
                {keySource === "env" ? (
                  <Field>
                    <FieldLabel htmlFor="edit-cred-key-env">Private Key Env Var</FieldLabel>
                    <Input
                      id="edit-cred-key-env"
                      name="github_app_private_key_env"
                      type="text"
                      className="font-mono text-xs"
                      defaultValue={credential.github_app_private_key_env ?? ""}
                      spellCheck={false}
                      required
                    />
                  </Field>
                ) : (
                  <Field>
                    <FieldLabel htmlFor="edit-cred-key-file">Private Key Secret File Path</FieldLabel>
                    <Input
                      id="edit-cred-key-file"
                      name="github_app_private_key_file"
                      type="text"
                      className="font-mono text-xs"
                      defaultValue={credential.github_app_private_key_file ?? ""}
                      spellCheck={false}
                      required
                    />
                  </Field>
                )}
              </div>
            )}
          </FieldGroup>

          <div className="mt-2 flex items-center justify-end gap-2 border-t border-border pt-3">
            <Button type="button" variant="outline" size="sm" onClick={onClose}>
              Cancel
            </Button>
            <Button type="submit" variant="default" size="sm" disabled={busy}>
              {busy ? "Saving…" : "Save Profile"}
            </Button>
          </div>
          </fetcher.Form>
        </SheetBody>
      </SheetContent>
    </Sheet>
  );
}

function CreateDiscoverySourceSheet({
  credentials,
  onSuccess,
  onClose,
}: {
  credentials: ForgeCredentialRecord[];
  onSuccess: (message: string) => void;
  onClose: () => void;
}) {
  const fetcher = useFetcher<SettingsActionResult>();
  const [forge, setForge] = useState<DiscoveryForge>("github");
  const [authMode, setAuthMode] = useState<"none" | "profile" | "pat">("pat");
  const [credentialProfileId, setCredentialProfileId] = useState("");
  const matchingProfiles = credentials.filter((c) => c.forge === forge);
  const busy = fetcher.state !== "idle";

  useEffect(() => {
    if (fetcher.state === "idle" && fetcher.data?.ok && fetcher.data.message) {
      onSuccess(fetcher.data.message);
      onClose();
    }
  }, [fetcher.state, fetcher.data, onSuccess, onClose]);

  return (
    <Sheet open onOpenChange={(open) => !open && onClose()}>
      <SheetContent className="sm:max-w-[520px]" closeLabel="Close add discovery source drawer">
        <SheetHeader>
          <SheetTitle>Add Discovery Source</SheetTitle>
          <SheetDescription>
            Automatically enumerate a GitHub Organization or GitLab Group using a reusable
            credential profile (including GitHub Apps) or an uppercase PAT env var name.
          </SheetDescription>
        </SheetHeader>

        <SheetBody>
          {fetcher.data?.error && (
            <Alert variant="danger" role="alert">
              <AlertTriangle aria-hidden="true" />
              <AlertDescription>{fetcher.data.error}</AlertDescription>
            </Alert>
          )}

          <fetcher.Form method="post" className="flex flex-col gap-3.5">
          <input type="hidden" name="intent" value="create_discovery_source" />
          <FieldGroup>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <Field>
                <FieldLabel htmlFor="disc-forge">Forge</FieldLabel>
                <NativeSelect
                  id="disc-forge"
                  name="forge"
                  value={forge}
                  onChange={(e) => {
                    const next = e.target.value as DiscoveryForge;
                    setForge(next);
                    if (
                      credentialProfileId &&
                      !credentials.some(
                        (c) => String(c.id) === credentialProfileId && c.forge === next,
                      )
                    ) {
                      setCredentialProfileId("");
                    }
                  }}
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
                <FieldLabel htmlFor="disc-auth-mode">Discovery Auth Mode</FieldLabel>
                <NativeSelect
                  id="disc-auth-mode"
                  name="auth_mode"
                  value={authMode}
                  onChange={(e) => setAuthMode(e.target.value as "none" | "profile" | "pat")}
                >
                  <option value="none">None (public org/group)</option>
                  <option value="profile">Credential Profile (reusable)</option>
                  <option value="pat">Inline PAT (token_env)</option>
                </NativeSelect>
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

            {authMode === "profile" && (
              <Field>
                <FieldLabel htmlFor="disc-credential-profile-id">
                  Credential Profile ({forge})
                </FieldLabel>
                <NativeSelect
                  id="disc-credential-profile-id"
                  name="credential_profile_id"
                  value={credentialProfileId}
                  onChange={(e) => setCredentialProfileId(e.target.value)}
                  required
                >
                  <option value="">Select a {forge} credential profile…</option>
                  {matchingProfiles.map((profile) => (
                    <option key={profile.id} value={String(profile.id)}>
                      {profile.name} ({profile.auth_kind === "github_app" ? "GitHub App" : "PAT"})
                    </option>
                  ))}
                </NativeSelect>
              </Field>
            )}

            {authMode === "pat" && (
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
            )}

            <Field>
              <FieldLabel htmlFor="disc-webhook-token-env">
                Least-Privilege Webhook Token Env Var (optional)
              </FieldLabel>
              <Input
                id="disc-webhook-token-env"
                name="webhook_token_env"
                type="text"
                className="font-mono text-xs"
                placeholder="GITHUB_WEBHOOK_ADMIN_TOKEN"
                spellCheck={false}
              />
              <FieldDescription>
                Used strictly for <code className="mono">auto_provision_webhook</code> API calls;
                leave blank to reuse the discovery credential.
              </FieldDescription>
            </Field>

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

          <div className="mt-2 flex items-center justify-end gap-2 border-t border-border pt-3">
            <Button type="button" variant="outline" size="sm" onClick={onClose}>
              Cancel
            </Button>
            <Button type="submit" variant="default" size="sm" disabled={busy}>
              {busy ? "Adding…" : "Add Discovery Source"}
            </Button>
          </div>
          </fetcher.Form>
        </SheetBody>
      </SheetContent>
    </Sheet>
  );
}

function EditDiscoverySourceSheet({
  source,
  credentials,
  onSuccess,
  onClose,
}: {
  source: DiscoverySourceRecord;
  credentials: ForgeCredentialRecord[];
  onSuccess: (message: string) => void;
  onClose: () => void;
}) {
  const fetcher = useFetcher<SettingsActionResult>();
  const initialAuthMode: "none" | "profile" | "pat" =
    source.credential_profile_id != null ? "profile" : source.token_env ? "pat" : "none";
  const [authMode, setAuthMode] = useState<"none" | "profile" | "pat">(initialAuthMode);
  const [credentialProfileId, setCredentialProfileId] = useState(
    source.credential_profile_id != null ? String(source.credential_profile_id) : "",
  );
  const matchingProfiles = credentials.filter((c) => c.forge === source.forge);
  const busy = fetcher.state !== "idle";

  useEffect(() => {
    if (fetcher.state === "idle" && fetcher.data?.ok && fetcher.data.message) {
      onSuccess(fetcher.data.message);
      onClose();
    }
  }, [fetcher.state, fetcher.data, onSuccess, onClose]);

  return (
    <Sheet open onOpenChange={(open) => !open && onClose()}>
      <SheetContent className="sm:max-w-[520px]" closeLabel="Close edit discovery source drawer">
        <SheetHeader>
          <SheetTitle>Edit Discovery Source</SheetTitle>
          <SheetDescription>
            Update filters, credential profile or env var names, webhook provisioning, or sync
            interval for{" "}
            <code className="mono">
              {source.forge}:{source.org_or_group}
            </code>
            . Clear any optional field to unset it.
          </SheetDescription>
        </SheetHeader>

        <SheetBody>
          {fetcher.data?.error && (
            <Alert variant="danger" role="alert">
              <AlertTriangle aria-hidden="true" />
              <AlertDescription>{fetcher.data.error}</AlertDescription>
            </Alert>
          )}

          <fetcher.Form key={source.id} method="post" className="flex flex-col gap-3.5">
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
                <FieldLabel htmlFor="edit-disc-auth-mode">Discovery Auth Mode</FieldLabel>
                <NativeSelect
                  id="edit-disc-auth-mode"
                  name="auth_mode"
                  value={authMode}
                  onChange={(e) => setAuthMode(e.target.value as "none" | "profile" | "pat")}
                >
                  <option value="none">None (public org/group)</option>
                  <option value="profile">Credential Profile (reusable)</option>
                  <option value="pat">Inline PAT (token_env)</option>
                </NativeSelect>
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

            {authMode === "profile" && (
              <Field>
                <FieldLabel htmlFor="edit-disc-credential-profile-id">
                  Credential Profile ({source.forge})
                </FieldLabel>
                <NativeSelect
                  id="edit-disc-credential-profile-id"
                  name="credential_profile_id"
                  value={credentialProfileId}
                  onChange={(e) => setCredentialProfileId(e.target.value)}
                  required
                >
                  <option value="">Select a {source.forge} credential profile…</option>
                  {source.credential_profile_id != null &&
                    !matchingProfiles.some((p) => p.id === source.credential_profile_id) && (
                      <option value={String(source.credential_profile_id)}>
                        {source.credential_profile_name ?? `#${source.credential_profile_id}`}
                      </option>
                    )}
                  {matchingProfiles.map((profile) => (
                    <option key={profile.id} value={String(profile.id)}>
                      {profile.name} ({profile.auth_kind === "github_app" ? "GitHub App" : "PAT"})
                    </option>
                  ))}
                </NativeSelect>
              </Field>
            )}

            {authMode === "pat" && (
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
            )}

            <Field>
              <FieldLabel htmlFor="edit-disc-webhook-token-env">
                Least-Privilege Webhook Token Env Var (optional)
              </FieldLabel>
              <Input
                id="edit-disc-webhook-token-env"
                name="webhook_token_env"
                type="text"
                className="font-mono text-xs"
                defaultValue={source.webhook_token_env ?? ""}
                placeholder="GITHUB_WEBHOOK_ADMIN_TOKEN"
                spellCheck={false}
              />
            </Field>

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

          <div className="mt-2 flex items-center justify-end gap-2 border-t border-border pt-3">
            <Button type="button" variant="outline" size="sm" onClick={onClose}>
              Cancel
            </Button>
            <Button type="submit" variant="default" size="sm" disabled={busy}>
              {busy ? "Saving…" : "Save Changes"}
            </Button>
          </div>
          </fetcher.Form>
        </SheetBody>
      </SheetContent>
    </Sheet>
  );
}

function CredentialRowActions({
  credential,
  totalRefs,
  onEdit,
  onFeedback,
}: {
  credential: ForgeCredentialRecord;
  totalRefs: number;
  onEdit: () => void;
  onFeedback: (tab: "credentials", kind: "success" | "danger", text: string) => void;
}) {
  const deleteFetcher = useFetcher<SettingsActionResult>();
  const lastDataRef = useRef<SettingsActionResult | undefined>(undefined);
  const deleting = deleteFetcher.state !== "idle";

  useEffect(() => {
    if (
      deleteFetcher.state === "idle" &&
      deleteFetcher.data &&
      deleteFetcher.data !== lastDataRef.current
    ) {
      lastDataRef.current = deleteFetcher.data;
      if (deleteFetcher.data.error) {
        onFeedback("credentials", "danger", deleteFetcher.data.error);
      } else if (deleteFetcher.data.message) {
        onFeedback("credentials", "success", deleteFetcher.data.message);
      }
    }
  }, [deleteFetcher.state, deleteFetcher.data, onFeedback]);

  return (
    <div className="inline-flex items-center justify-end gap-1.5">
      <Button
        id={`edit-credential-${credential.id}-btn`}
        type="button"
        variant="ghost"
        size="icon-sm"
        disabled={deleting}
        aria-label={`Edit credential profile ${credential.name}`}
        onClick={onEdit}
      >
        <Pencil aria-hidden="true" />
      </Button>
      <ConfirmActionButton
        id={`delete-credential-${credential.id}-btn`}
        triggerAriaLabel={`Delete credential profile ${credential.name}`}
        triggerIcon={<Trash2 aria-hidden="true" />}
        variant="ghost"
        size="icon-sm"
        disabled={deleting}
        dialogTitle={`Delete credential profile '${credential.name}'?`}
        dialogDescription={
          totalRefs > 0
            ? `Currently referenced by ${credential.repos_count} repo(s) and ${credential.discovery_sources_count} discovery source(s). Deletion will be rejected (409) until detached.`
            : "Removes this unused credential profile from PostgreSQL."
        }
        confirmLabel="Delete Profile"
        onConfirm={() => {
          const fd = new FormData();
          fd.set("intent", "delete_credential");
          fd.set("credential_id", String(credential.id));
          deleteFetcher.submit(fd, { method: "post" });
        }}
      />
    </div>
  );
}

function DiscoverySourceRowActions({
  source,
  onEdit,
  onFeedback,
}: {
  source: DiscoverySourceRecord;
  onEdit: () => void;
  onFeedback: (tab: "discovery", kind: "success" | "danger", text: string) => void;
}) {
  const syncFetcher = useFetcher<SettingsActionResult>();
  const toggleFetcher = useFetcher<SettingsActionResult>();
  const deleteFetcher = useFetcher<SettingsActionResult>();
  const lastSyncRef = useRef<SettingsActionResult | undefined>(undefined);
  const lastToggleRef = useRef<SettingsActionResult | undefined>(undefined);
  const lastDeleteRef = useRef<SettingsActionResult | undefined>(undefined);

  useEffect(() => {
    if (
      syncFetcher.state === "idle" &&
      syncFetcher.data &&
      syncFetcher.data !== lastSyncRef.current
    ) {
      lastSyncRef.current = syncFetcher.data;
      if (syncFetcher.data.error) onFeedback("discovery", "danger", syncFetcher.data.error);
      else if (syncFetcher.data.message) onFeedback("discovery", "success", syncFetcher.data.message);
    }
  }, [syncFetcher.state, syncFetcher.data, onFeedback]);

  useEffect(() => {
    if (
      toggleFetcher.state === "idle" &&
      toggleFetcher.data &&
      toggleFetcher.data !== lastToggleRef.current
    ) {
      lastToggleRef.current = toggleFetcher.data;
      if (toggleFetcher.data.error) onFeedback("discovery", "danger", toggleFetcher.data.error);
      else if (toggleFetcher.data.message) onFeedback("discovery", "success", toggleFetcher.data.message);
    }
  }, [toggleFetcher.state, toggleFetcher.data, onFeedback]);

  useEffect(() => {
    if (
      deleteFetcher.state === "idle" &&
      deleteFetcher.data &&
      deleteFetcher.data !== lastDeleteRef.current
    ) {
      lastDeleteRef.current = deleteFetcher.data;
      if (deleteFetcher.data.error) onFeedback("discovery", "danger", deleteFetcher.data.error);
      else if (deleteFetcher.data.message) onFeedback("discovery", "success", deleteFetcher.data.message);
    }
  }, [deleteFetcher.state, deleteFetcher.data, onFeedback]);

  const busy =
    syncFetcher.state !== "idle" ||
    toggleFetcher.state !== "idle" ||
    deleteFetcher.state !== "idle";

  return (
    <div className="inline-flex items-center justify-end gap-1.5">
      <Button
        id={`edit-discovery-${source.id}-btn`}
        type="button"
        variant="ghost"
        size="icon-sm"
        disabled={busy}
        aria-label={`Edit discovery source ${source.org_or_group}`}
        onClick={onEdit}
      >
        <Pencil aria-hidden="true" />
      </Button>
      <Button
        id={`sync-discovery-${source.id}-btn`}
        type="button"
        variant="outline"
        size="sm"
        disabled={busy}
        onClick={() => {
          const fd = new FormData();
          fd.set("intent", "sync_discovery_source");
          fd.set("source_id", String(source.id));
          syncFetcher.submit(fd, { method: "post" });
        }}
      >
        <RefreshCw aria-hidden="true" />
        Sync Now
      </Button>
      <Button
        id={`toggle-discovery-${source.id}-btn`}
        type="button"
        variant="ghost"
        size="sm"
        disabled={busy}
        onClick={() => {
          const fd = new FormData();
          fd.set("intent", "toggle_discovery_source");
          fd.set("source_id", String(source.id));
          fd.set("enabled", source.enabled ? "false" : "true");
          toggleFetcher.submit(fd, { method: "post" });
        }}
      >
        {source.enabled ? "Pause" : "Resume"}
      </Button>
      <ConfirmActionButton
        id={`delete-discovery-${source.id}-btn`}
        triggerAriaLabel={`Delete discovery source ${source.org_or_group}`}
        triggerIcon={<Trash2 aria-hidden="true" />}
        variant="ghost"
        size="icon-sm"
        disabled={busy}
        dialogTitle={`Delete discovery source ${source.org_or_group}?`}
        dialogDescription="Removes this discovery source configuration. Previously discovered repositories, snapshots, and audit records are preserved."
        confirmLabel="Delete Source"
        onConfirm={() => {
          const fd = new FormData();
          fd.set("intent", "delete_discovery_source");
          fd.set("source_id", String(source.id));
          deleteFetcher.submit(fd, { method: "post" });
        }}
      />
    </div>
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
    credentials = [],
    credentialsTotal = credentials.length,
    credentialsError = null,
    page,
    pageSize,
    filters,
    serverNowMs,
  } = loaderData;
  const { overview } = useOutletContext<ConsoleOutletContext>();
  const actionData = useActionData<SettingsActionResult>();
  const navigation = useNavigation();
  const [searchParams, setSearchParams] = useSearchParams();
  const [createOpen, setCreateOpen] = useState(false);
  const [editingSource, setEditingSource] = useState<DiscoverySourceRecord | null>(null);
  const [createCredOpen, setCreateCredOpen] = useState(false);
  const [editingCred, setEditingCred] = useState<ForgeCredentialRecord | null>(null);
  const [dismissedActionData, setDismissedActionData] = useState<SettingsActionResult | undefined>(undefined);
  const [banner, setBanner] = useState<{
    tab: "settings" | "credentials" | "discovery";
    kind: "success" | "danger";
    text: string;
  } | null>(null);
  const settingsHeadingId = useId();
  const auditHeadingId = useId();
  const credentialsHeadingId = useId();
  const discoveryHeadingId = useId();
  const generalTabRef = useRef<HTMLButtonElement>(null);
  const credentialsTabRef = useRef<HTMLButtonElement>(null);
  const discoveryTabRef = useRef<HTMLButtonElement>(null);

  const rawTab = searchParams.get("tab");
  const activeTab: "settings" | "credentials" | "discovery" =
    rawTab === "discovery" ? "discovery" : rawTab === "credentials" ? "credentials" : "settings";
  const saving = navigation.state === "submitting";
  const totalPages = Math.max(1, Math.ceil(auditTotal / pageSize));
  const isOutOfRangePage = page > totalPages && page > 1;
  const hasFilters = Boolean(filters.actor || filters.action || filters.targetType);

  const intentTab = (intent?: string): "settings" | "credentials" | "discovery" => {
    if (!intent || intent === "save_settings") return "settings";
    if (intent.includes("credential")) return "credentials";
    return "discovery";
  };

  const handleRowFeedback = useCallback(
    (tab: "credentials" | "discovery", kind: "success" | "danger", text: string) => {
      setBanner({ tab, kind, text });
    },
    [],
  );

  const switchTab = (tab: "settings" | "credentials" | "discovery") => {
    setBanner(null);
    setDismissedActionData(actionData);
    const next = new URLSearchParams(searchParams);
    if (tab === "settings") {
      next.delete("tab");
    } else {
      next.set("tab", tab);
    }
    setSearchParams(next);
  };

  const TAB_ORDER: readonly ("settings" | "credentials" | "discovery")[] = [
    "settings",
    "credentials",
    "discovery",
  ];

  const handleTabKeyDown = (e: React.KeyboardEvent<HTMLButtonElement>) => {
    const currentIdx = TAB_ORDER.indexOf(activeTab);
    let nextIdx = -1;
    if (e.key === "ArrowRight") nextIdx = (currentIdx + 1) % TAB_ORDER.length;
    else if (e.key === "ArrowLeft") nextIdx = (currentIdx - 1 + TAB_ORDER.length) % TAB_ORDER.length;
    else if (e.key === "Home") nextIdx = 0;
    else if (e.key === "End") nextIdx = TAB_ORDER.length - 1;
    if (nextIdx === -1) return;
    e.preventDefault();
    const nextTab = TAB_ORDER[nextIdx]!;
    switchTab(nextTab);
    const refMap = {
      settings: generalTabRef,
      credentials: credentialsTabRef,
      discovery: discoveryTabRef,
    } as const;
    refMap[nextTab].current?.focus();
  };

  const activeActionData =
    actionData && actionData !== dismissedActionData
      ? intentTab(actionData.intent) === activeTab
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
            Global snapshot/embedding defaults, reusable credential profiles, Org/Group
            auto-discovery, RustFS &amp; <code className="mono">svc-embed</code> health diagnostics,
            and audit events.
          </p>
        </div>

        <div
          role="tablist"
          aria-label="Settings sections"
          className="inline-flex items-center gap-1 rounded-sm border border-border bg-secondary p-1"
        >
          <Button
            ref={generalTabRef}
            id="settings-tab-general"
            type="button"
            role="tab"
            aria-selected={activeTab === "settings"}
            aria-controls="settings-panel-general"
            tabIndex={activeTab === "settings" ? 0 : -1}
            variant={activeTab === "settings" ? "default" : "ghost"}
            size="sm"
            onClick={() => switchTab("settings")}
            onKeyDown={handleTabKeyDown}
          >
            <Settings aria-hidden="true" />
            Settings &amp; Audit
          </Button>
          <Button
            ref={credentialsTabRef}
            id="settings-tab-credentials"
            type="button"
            role="tab"
            aria-selected={activeTab === "credentials"}
            aria-controls="settings-panel-credentials"
            tabIndex={activeTab === "credentials" ? 0 : -1}
            variant={activeTab === "credentials" ? "default" : "ghost"}
            size="sm"
            onClick={() => switchTab("credentials")}
            onKeyDown={handleTabKeyDown}
          >
            <KeyRound aria-hidden="true" />
            {credentialsError ? "Credentials (!)" : `Credentials (${formatNumber(credentialsTotal)})`}
          </Button>
          <Button
            ref={discoveryTabRef}
            id="settings-tab-discovery"
            type="button"
            role="tab"
            aria-selected={activeTab === "discovery"}
            aria-controls="settings-panel-discovery"
            tabIndex={activeTab === "discovery" ? 0 : -1}
            variant={activeTab === "discovery" ? "default" : "ghost"}
            size="sm"
            onClick={() => switchTab("discovery")}
            onKeyDown={handleTabKeyDown}
          >
            <Radar aria-hidden="true" />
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
              <span>{overview?.embed_service?.model_id ?? "Embedding service"}</span>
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
              {overview?.embed_service?.error ?? "Isolated embedding pool"}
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
      <div
        id="settings-panel-general"
        role="tabpanel"
        aria-labelledby="settings-tab-general"
        tabIndex={0}
        className="grid grid-cols-1 items-start gap-4 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring min-[1025px]:grid-cols-[minmax(0,1fr)_minmax(0,1.25fr)]"
      >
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
                    <span>Enable Semantic Embeddings</span>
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
                <EmptyDescription>
                  {isOutOfRangePage
                    ? auditTotal > 0
                      ? `Page ${page} is out of range (${formatNumber(auditTotal)} total across ${totalPages} ${totalPages === 1 ? "page" : "pages"}).`
                      : `Page ${page} is empty.`
                    : "No audit events match the current filter."}
                </EmptyDescription>
                {isOutOfRangePage && (
                  <div className="mt-3 flex flex-wrap items-center justify-center gap-2">
                    <Button type="button" variant="outline" size="sm" onClick={() => goToPage(1)}>
                      Back to page 1
                    </Button>
                    {totalPages > 1 && (
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        onClick={() => goToPage(totalPages)}
                      >
                        Go to page {totalPages}
                      </Button>
                    )}
                  </div>
                )}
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
                          <summary className="mono cursor-pointer rounded-sm text-[11.5px] text-ink-secondary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring">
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

          {(totalPages > 1 || page > 1) && (
            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border px-4 py-2.5 text-xs text-muted-foreground">
              <span className="mono">
                Page {page} of {totalPages} ({formatNumber(auditTotal)} total)
              </span>
              <div className="flex items-center gap-1.5">
                {isOutOfRangePage && (
                  <Button type="button" variant="outline" size="sm" onClick={() => goToPage(1)}>
                    Back to page 1
                  </Button>
                )}
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={page <= 1}
                  onClick={() => goToPage(Math.max(1, Math.min(page - 1, totalPages)))}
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
      ) : activeTab === "credentials" ? (
        <div
          id="settings-panel-credentials"
          role="tabpanel"
          aria-labelledby="settings-tab-credentials"
          tabIndex={0}
          className="focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
        <Card>
          <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2">
            <div>
              <CardTitle id={credentialsHeadingId}>
                <KeyRound />
                Credential Profiles ({formatNumber(credentialsTotal)})
              </CardTitle>
              <CardDescription>
                Reusable PAT env-var and GitHub App profiles shared across repositories and
                discovery sources. In-use profiles cannot be deleted until detached.
              </CardDescription>
            </div>
            <Button
              id="add-credential-btn"
              type="button"
              variant="default"
              size="sm"
              onClick={() => setCreateCredOpen(true)}
            >
              <Plus />
              Add Credential Profile
            </Button>
          </CardHeader>

          {credentialsError && (
            <div className="px-4 pt-3">
              <Alert id="credentials-load-error" variant="danger" role="alert">
                <AlertTriangle />
                <AlertDescription>{credentialsError}</AlertDescription>
              </Alert>
            </div>
          )}

          <TableContainer tabIndex={0} role="region" aria-labelledby={credentialsHeadingId}>
            {credentials.length === 0 ? (
              <Empty>
                <EmptyDescription>
                  {credentialsError
                    ? "Unable to load credential profiles. Resolve the error above and reload the page."
                    : "No reusable forge credential profiles configured yet."}
                </EmptyDescription>
              </Empty>
            ) : (
              <Table>
                <TableHeader>
                  <TableRow className="hover:bg-transparent">
                    <TableHead>Name</TableHead>
                    <TableHead>Forge</TableHead>
                    <TableHead>Auth Type</TableHead>
                    <TableHead>Secret References</TableHead>
                    <TableHead>Usage</TableHead>
                    <TableHead>Updated</TableHead>
                    <TableHead className="text-right">Actions</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {credentials.map((cred) => {
                    const totalRefs = cred.repos_count + cred.discovery_sources_count;
                    return (
                      <TableRow key={cred.id}>
                        <TableCell>
                          <div className="flex flex-col gap-0.5">
                            <span className="mono text-xs font-semibold text-foreground">
                              {cred.name}
                            </span>
                            {cred.api_base_url && (
                              <span
                                className="mono max-w-[220px] truncate text-[11px] text-muted-foreground"
                                title={cred.api_base_url}
                              >
                                {cred.api_base_url}
                              </span>
                            )}
                          </div>
                        </TableCell>
                        <TableCell>
                          <Badge variant="neutral">{cred.forge}</Badge>
                        </TableCell>
                        <TableCell>
                          <Badge variant={cred.auth_kind === "github_app" ? "info" : "neutral"}>
                            {cred.auth_kind === "github_app" ? "GitHub App" : "PAT"}
                          </Badge>
                        </TableCell>
                        <TableCell>
                          <div className="flex flex-col gap-0.5 font-mono text-[11.5px] text-ink-secondary">
                            {cred.auth_kind === "pat" ? (
                              <span>token_env: {cred.token_env ?? "—"}</span>
                            ) : (
                              <>
                                <span>
                                  app #{cred.github_app_id} · inst #{cred.github_app_installation_id}
                                </span>
                                <span
                                  className="max-w-[240px] truncate text-[11px] text-muted-foreground"
                                  title={
                                    cred.github_app_private_key_env ??
                                    cred.github_app_private_key_file ??
                                    undefined
                                  }
                                >
                                  {cred.github_app_private_key_env
                                    ? `key env: ${cred.github_app_private_key_env}`
                                    : `key file: ${cred.github_app_private_key_file}`}
                                </span>
                              </>
                            )}
                          </div>
                        </TableCell>
                        <TableCell>
                          {totalRefs === 0 ? (
                            <Badge variant="neutral">Unused</Badge>
                          ) : (
                            <Badge variant="info" className="mono text-[11px]">
                              {cred.repos_count} repo{cred.repos_count === 1 ? "" : "s"} ·{" "}
                              {cred.discovery_sources_count} source
                              {cred.discovery_sources_count === 1 ? "" : "s"}
                            </Badge>
                          )}
                        </TableCell>
                        <TableCell className="mono text-xs text-muted-foreground">
                          {formatRelativeAge(cred.updated_at, serverNowMs)}
                        </TableCell>
                        <TableCell className="text-right">
                          <CredentialRowActions
                            credential={cred}
                            totalRefs={totalRefs}
                            onEdit={() => setEditingCred(cred)}
                            onFeedback={handleRowFeedback}
                          />
                        </TableCell>
                      </TableRow>
                    );
                  })}
                </TableBody>
              </Table>
            )}
          </TableContainer>
        </Card>
        </div>
      ) : (
        <div
          id="settings-panel-discovery"
          role="tabpanel"
          aria-labelledby="settings-tab-discovery"
          tabIndex={0}
          className="focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
        <Card>
          <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2">
            <div>
              <CardTitle id={discoveryHeadingId}>
                <Radar />
                Discovery Sources ({formatNumber(discoveryTotal)})
              </CardTitle>
              <CardDescription>
                Periodically enumerate GitHub Orgs and GitLab Groups under PostgreSQL leader
                election. Only credential profile references and env-var names are stored.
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
                              {src.credential_profile_id != null
                                ? `profile: ${src.credential_profile_name ?? `#${src.credential_profile_id}`}${
                                    src.credential_profile_auth_kind
                                      ? ` (${src.credential_profile_auth_kind})`
                                      : ""
                                  }`
                                : `auth: ${src.token_env ?? "public"}`}
                              {src.require_eidos_dir ? " · eidos/" : ""}
                            </span>
                            {src.webhook_token_env && (
                              <span className="mono">wh-token: {src.webhook_token_env}</span>
                            )}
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
                          <DiscoverySourceRowActions
                            source={src}
                            onEdit={() => setEditingSource(src)}
                            onFeedback={handleRowFeedback}
                          />
                        </TableCell>
                      </TableRow>
                    );
                  })}
                </TableBody>
              </Table>
            )}
          </TableContainer>
        </Card>
        </div>
      )}

      {createCredOpen && (
        <CreateCredentialSheet
          onSuccess={(msg) => setBanner({ tab: "credentials", kind: "success", text: msg })}
          onClose={() => setCreateCredOpen(false)}
        />
      )}

      {editingCred && (
        <EditCredentialSheet
          credential={editingCred}
          onSuccess={(msg) => setBanner({ tab: "credentials", kind: "success", text: msg })}
          onClose={() => setEditingCred(null)}
        />
      )}

      {createOpen && (
        <CreateDiscoverySourceSheet
          credentials={credentials}
          onSuccess={(msg) => setBanner({ tab: "discovery", kind: "success", text: msg })}
          onClose={() => setCreateOpen(false)}
        />
      )}

      {editingSource && (
        <EditDiscoverySourceSheet
          source={editingSource}
          credentials={credentials}
          onSuccess={(msg) => setBanner({ tab: "discovery", kind: "success", text: msg })}
          onClose={() => setEditingSource(null)}
        />
      )}
    </>
  );
}
