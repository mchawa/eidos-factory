import {
  AlertTriangle,
  CheckCircle2,
  Cpu,
  Database,
  ExternalLink,
  FileUp,
  History,
  Loader2,
  Pencil,
  Plus,
  RefreshCw,
  Search,
  Server,
  Shield,
  Terminal,
  Trash2,
  Upload,
  Webhook,
} from "lucide-react";
import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import {
  Form,
  Link,
  useFetcher,
  useOutletContext,
  useSearchParams,
} from "react-router";

import type { ConsoleOutletContext } from "./console-layout";
import type { Route } from "./+types/repos";
import { ConfirmActionButton } from "~/components/ConfirmActionButton";
import { ConsoleRouteErrorBoundary } from "~/components/ConsoleErrorPanel";
import { CopySnippetButton } from "~/components/CopySnippetButton";
import { StatusBadge } from "~/components/StatusBadge";
import { Alert, AlertDescription } from "~/components/ui/alert";
import { Badge } from "~/components/ui/badge";
import { Button } from "~/components/ui/button";
import {
  Card,
  CardAction,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "~/components/ui/card";
import { Empty, EmptyDescription } from "~/components/ui/empty";
import { Field, FieldDescription, FieldGroup, FieldLabel } from "~/components/ui/field";
import { Input } from "~/components/ui/input";
import { NativeSelect } from "~/components/ui/native-select";
import { Separator } from "~/components/ui/separator";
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
import { Textarea } from "~/components/ui/textarea";
import { ApiIndexError, createApiIndexClient, rethrowIfAuthError } from "~/lib/api.server";
import {
  MAX_BULK_REPOS,
  parseBulkReposInput,
  SAMPLE_BULK_JSON,
  SAMPLE_BULK_YAML,
} from "~/lib/bulk-import";
import { formatBytes, formatNumber, formatRelativeAge, shortHash } from "~/lib/format";
import { assertSameOriginMutation, requireAdminSession } from "~/lib/session.server";
import type {
  AdminRepoItem,
  BulkImportItemError,
  ForgeCredentialRecord,
  IndexJobRecord,
  RepoAuthMode,
  RepoForge,
  RepoSnapshotsResponse,
  ServerSettingsRecord,
  SnapshotRecord,
} from "~/lib/types";
import {
  parseIntStrict,
  parseTrackedBranchesInput,
  validateBranchName,
  validateEnvVarRef,
  validateHttpsCloneUrl,
  validateRepoSlug,
  validateSecretFileRef,
} from "~/lib/validation";

const DEFAULT_PUBLIC_API_URL = "http://localhost:8081";
const PAGE_SIZE = 50;
const MAX_BULK_FILE_BYTES = 2 * 1024 * 1024; // 2 MiB safety cap for client file upload

export { ConsoleRouteErrorBoundary as ErrorBoundary };

export const meta: Route.MetaFunction = ({ loaderData }) => [
  {
    title:
      loaderData && typeof loaderData.total === "number"
        ? `Repositories (${loaderData.total}) — Eidos Remote Index Console`
        : "Repositories & Snapshots — Eidos Remote Index Console",
  },
  {
    name: "description",
    content:
      "Manage 100+ indexed repositories, bulk JSON/YAML imports, snapshot rebuilds, and developer eidos/eidos.yaml configuration.",
  },
];

export function resolvePublicApiBaseUrl(publicUrl: string | null | undefined): string {
  const cleaned = (publicUrl ?? "").trim().replace(/\/+$/, "");
  return cleaned || DEFAULT_PUBLIC_API_URL;
}

export function buildEidosYamlSnippet(
  publicApiUrl: string | null | undefined,
  repoId: number | null | undefined,
): string {
  const baseUrl = resolvePublicApiBaseUrl(publicApiUrl);
  const safeRepoId =
    typeof repoId === "number" && Number.isInteger(repoId) && repoId > 0 ? repoId : 1;
  return [
    "version: 1",
    "context:",
    "  index:",
    `    remote_url: ${JSON.stringify(baseUrl)}`,
    `    repo_id: ${safeRepoId}`,
    "    auto_seed: true",
    "  semantic:",
    "    remote_embed_docs: false",
  ].join("\n");
}

export function buildDeveloperPullSnippet(): string {
  return [
    'export EIDOS_INDEX_REMOTE_TOKEN="<PASTE_SCOPED_READ_TOKEN>"',
    "eidos index pull",
  ].join("\n");
}

function parseOptionalIntField(
  raw: FormDataEntryValue | null,
  opts: { min: number; max: number },
): { ok: true; value: number | null } | { ok: false } {
  const trimmed = String(raw ?? "").trim();
  if (!trimmed) {
    return { ok: true, value: null };
  }
  const parsed = parseIntStrict(trimmed, opts);
  if (parsed === null) {
    return { ok: false };
  }
  return { ok: true, value: parsed };
}

export async function loader({ request }: Route.LoaderArgs) {
  const session = requireAdminSession(request);
  const url = new URL(request.url);
  const q = (url.searchParams.get("q") ?? "").trim();
  const forgeParam = (url.searchParams.get("forge") ?? "").trim();
  const forge =
    forgeParam === "github" || forgeParam === "gitlab" || forgeParam === "bare_git"
      ? forgeParam
      : "";
  const enabledParam = (url.searchParams.get("enabled") ?? "").trim();
  const enabled =
    enabledParam === "true" ? true : enabledParam === "false" ? false : undefined;
  const page = Math.max(1, parseIntStrict(url.searchParams.get("page"), { min: 1, defaultValue: 1 }) ?? 1);
  const offset = (page - 1) * PAGE_SIZE;

  const client = createApiIndexClient({
    apiToken: session.token,
    actor: session.actor,
  });

  try {
    const [reposPage, settings, credentialsPage] = await Promise.all([
      client.listRepos({
        q: q || undefined,
        forge: forge || undefined,
        enabled,
        limit: PAGE_SIZE,
        offset,
      }),
      client.getSettings().catch((): ServerSettingsRecord | null => null),
      client.listCredentials({ limit: 500, offset: 0 }).catch((err) => {
        rethrowIfAuthError(err, request);
        return { items: [] as ForgeCredentialRecord[], total: 0, limit: 500, offset: 0 };
      }),
    ]);

    return {
      repos: reposPage.items,
      total: reposPage.total,
      credentials: credentialsPage.items,
      page,
      pageSize: PAGE_SIZE,
      filters: { q, forge, enabled: enabledParam },
      settings,
      serverNowMs: Date.now(),
    };
  } catch (err) {
    rethrowIfAuthError(err, request);
    throw err;
  }
}

export interface ReposActionResult {
  ok?: boolean;
  message?: string;
  warning?: string;
  error?: string;
  errors?: BulkImportItemError[];
}

export async function action({ request }: Route.ActionArgs) {
  assertSameOriginMutation(request);
  const session = requireAdminSession(request);
  const formData = await request.formData();
  const intent = String(formData.get("intent") ?? "").trim();
  const client = createApiIndexClient({
    apiToken: session.token,
    actor: session.actor,
  });

  try {
    if (intent === "rebuild_repo") {
      const repoId = parseIntStrict(formData.get("repo_id"), { min: 1 });
      if (repoId === null) {
        return Response.json({ error: "Invalid repo_id." }, { status: 400 });
      }
      const sha = String(formData.get("sha") ?? "").trim() || undefined;
      const rawBranch = String(formData.get("branch") ?? "").trim();
      let branch: string | undefined;
      if (rawBranch) {
        const branchRes = validateBranchName(rawBranch);
        if (!branchRes.ok) {
          return Response.json({ error: branchRes.error }, { status: 400 });
        }
        branch = branchRes.value;
      }
      const res = await client.rebuildRepo(repoId, {
        ...(sha ? { sha } : {}),
        ...(branch ? { branch } : {}),
      });
      const branchNote = branch ? ` on branch '${branch}'` : "";
      return {
        ok: true,
        message: `Queued rebuild job #${res.job.id} (${res.job.status}) for repository #${repoId}${branchNote}.`,
      } satisfies ReposActionResult;
    }

    if (intent === "save_repo") {
      const idRaw = String(formData.get("repo_id") ?? "").trim();
      const isEdit = Boolean(idRaw);

      const forgeRaw = String(formData.get("forge") ?? "github").trim().toLowerCase();
      if (forgeRaw !== "github" && forgeRaw !== "gitlab" && forgeRaw !== "bare_git") {
        return Response.json(
          { error: "forge must be github, gitlab, or bare_git." },
          { status: 400 },
        );
      }
      const forge: RepoForge = forgeRaw;

      const branchRes = validateBranchName(String(formData.get("default_branch") ?? "main"));
      if (!branchRes.ok) {
        return Response.json({ error: branchRes.error }, { status: 400 });
      }

      const trackedRaw = formData.has("tracked_branches")
        ? String(formData.get("tracked_branches") ?? "")
        : null;
      const trackedRes = parseTrackedBranchesInput(trackedRaw, branchRes.value);
      if (!trackedRes.ok) {
        return Response.json({ error: trackedRes.error }, { status: 400 });
      }

      const cloneUrlRes = validateHttpsCloneUrl(String(formData.get("clone_url") ?? ""), {
        required: forge === "bare_git",
      });
      if (!cloneUrlRes.ok) {
        return Response.json({ error: cloneUrlRes.error }, { status: 400 });
      }

      const hasAuthMode = formData.has("auth_mode");
      const hasTokenEnvField = formData.has("token_env");
      let tokenEnvValue: string | null = null;
      let credentialProfileId: number | null = null;
      let githubAppId: number | null = null;
      let githubAppInstallationId: number | null = null;
      let githubAppPrivateKeyEnv: string | null = null;
      let githubAppPrivateKeyFile: string | null = null;

      if (hasAuthMode) {
        const authModeRaw = String(formData.get("auth_mode") ?? "").trim().toLowerCase();
        if (authModeRaw === "profile") {
          if (forge === "bare_git") {
            return Response.json(
              { error: "Credential profiles are only supported for github or gitlab repositories." },
              { status: 400 },
            );
          }
          credentialProfileId = parseIntStrict(formData.get("credential_profile_id"), {
            min: 1,
            max: Number.MAX_SAFE_INTEGER,
          });
          if (credentialProfileId === null) {
            return Response.json(
              { error: "Select a reusable credential profile matching this forge." },
              { status: 400 },
            );
          }
        } else if (authModeRaw === "pat") {
          const tokenEnvRes = validateEnvVarRef(
            String(formData.get("token_env") ?? ""),
            "token_env",
          );
          if (!tokenEnvRes.ok) {
            return Response.json({ error: tokenEnvRes.error }, { status: 400 });
          }
          tokenEnvValue = tokenEnvRes.value;
        } else if (authModeRaw === "github_app") {
          if (forge !== "github") {
            return Response.json(
              { error: "GitHub App authentication is only supported for forge='github'." },
              { status: 400 },
            );
          }
          githubAppId = parseIntStrict(formData.get("github_app_id"), {
            min: 1,
            max: Number.MAX_SAFE_INTEGER,
          });
          if (githubAppId === null) {
            return Response.json(
              { error: "github_app_id must be a positive integer." },
              { status: 400 },
            );
          }
          githubAppInstallationId = parseIntStrict(formData.get("github_app_installation_id"), {
            min: 1,
            max: Number.MAX_SAFE_INTEGER,
          });
          if (githubAppInstallationId === null) {
            return Response.json(
              { error: "github_app_installation_id must be a positive integer." },
              { status: 400 },
            );
          }
          const keySource = String(formData.get("key_source") ?? "").trim().toLowerCase();
          const rawKeyEnv =
            keySource === "file" ? "" : String(formData.get("github_app_private_key_env") ?? "");
          const rawKeyFile =
            keySource === "env" ? "" : String(formData.get("github_app_private_key_file") ?? "");
          const keyEnvRes = validateEnvVarRef(rawKeyEnv, "github_app_private_key_env");
          if (!keyEnvRes.ok) {
            return Response.json({ error: keyEnvRes.error }, { status: 400 });
          }
          const keyFileRes = validateSecretFileRef(rawKeyFile, "github_app_private_key_file");
          if (!keyFileRes.ok) {
            return Response.json({ error: keyFileRes.error }, { status: 400 });
          }
          if (Boolean(keyEnvRes.value) === Boolean(keyFileRes.value)) {
            return Response.json(
              {
                error:
                  "Specify exactly one of github_app_private_key_env or github_app_private_key_file.",
              },
              { status: 400 },
            );
          }
          githubAppPrivateKeyEnv = keyEnvRes.value;
          githubAppPrivateKeyFile = keyFileRes.value;
        } else if (authModeRaw !== "none") {
          return Response.json({ error: `Unsupported auth_mode '${authModeRaw}'.` }, { status: 400 });
        }
      } else if (!isEdit || hasTokenEnvField) {
        const tokenEnvRes = validateEnvVarRef(
          String(formData.get("token_env") ?? ""),
          "token_env",
        );
        if (!tokenEnvRes.ok) {
          return Response.json({ error: tokenEnvRes.error }, { status: 400 });
        }
        tokenEnvValue = tokenEnvRes.value;
      }

      const webhookEnvRes = validateEnvVarRef(
        String(formData.get("webhook_secret_env") ?? ""),
        "webhook_secret_env",
      );
      if (!webhookEnvRes.ok) {
        return Response.json({ error: webhookEnvRes.error }, { status: 400 });
      }

      const depthRes = parseOptionalIntField(formData.get("history_depth"), {
        min: 1,
        max: 100_000,
      });
      if (!depthRes.ok) {
        return Response.json(
          { error: "history_depth must be blank or an integer between 1 and 100000." },
          { status: 400 },
        );
      }

      const maxSnapRes = parseOptionalIntField(formData.get("max_snapshots"), {
        min: 1,
        max: 100,
      });
      if (!maxSnapRes.ok) {
        return Response.json(
          { error: "max_snapshots must be blank or an integer between 1 and 100." },
          { status: 400 },
        );
      }

      const pollRes = parseOptionalIntField(formData.get("poll_interval_seconds"), {
        min: 0,
        max: 86_400,
      });
      if (!pollRes.ok) {
        return Response.json(
          { error: "poll_interval_seconds must be blank or an integer between 0 and 86400." },
          { status: 400 },
        );
      }

      const enabled = formData.get("enabled") === "on";
      const indexEnabled = formData.get("index_enabled") === "on";
      const portalEnabledRaw = String(formData.get("portal_enabled") ?? "").trim().toLowerCase();
      let portalEnabled: boolean | null;
      if (portalEnabledRaw === "" || portalEnabledRaw === "inherit") {
        portalEnabled = null;
      } else if (portalEnabledRaw === "true") {
        portalEnabled = true;
      } else if (portalEnabledRaw === "false") {
        portalEnabled = false;
      } else {
        return Response.json(
          { error: "portal_enabled must be blank (inherit), true, or false." },
          { status: 400 },
        );
      }

      const authPayload = hasAuthMode
        ? {
            credential_profile_id: credentialProfileId,
            token_env: tokenEnvValue,
            github_app_id: githubAppId,
            github_app_installation_id: githubAppInstallationId,
            github_app_private_key_env: githubAppPrivateKeyEnv,
            github_app_private_key_file: githubAppPrivateKeyFile,
          }
        : hasTokenEnvField
          ? { token_env: tokenEnvValue }
          : {};

      if (isEdit) {
        const rid = parseIntStrict(idRaw, { min: 1 });
        if (rid === null) {
          return Response.json({ error: "Invalid repo_id." }, { status: 400 });
        }
        await client.updateRepo(rid, {
          default_branch: branchRes.value,
          ...(trackedRaw !== null ? { tracked_branches: trackedRes.value } : {}),
          clone_url: cloneUrlRes.value,
          ...authPayload,
          webhook_secret_env: webhookEnvRes.value,
          enabled,
          index_enabled: indexEnabled,
          portal_enabled: portalEnabled,
          history_depth: depthRes.value,
          max_snapshots: maxSnapRes.value,
          poll_interval_seconds: pollRes.value,
        });
        return {
          ok: true,
          message: `Updated repository #${rid}.`,
        } satisfies ReposActionResult;
      }

      const slugRes = validateRepoSlug(String(formData.get("slug") ?? ""));
      if (!slugRes.ok) {
        return Response.json({ error: slugRes.error }, { status: 400 });
      }
      const triggerRebuild = formData.get("trigger_rebuild") === "on";

      const created = await client.createRepo({
        slug: slugRes.value,
        forge,
        default_branch: branchRes.value,
        tracked_branches: trackedRes.value,
        clone_url: cloneUrlRes.value,
        ...(hasAuthMode ? authPayload : { token_env: tokenEnvValue }),
        webhook_secret_env: webhookEnvRes.value,
        enabled,
        index_enabled: indexEnabled,
        portal_enabled: portalEnabled,
        history_depth: depthRes.value,
        max_snapshots: maxSnapRes.value,
        poll_interval_seconds: pollRes.value,
        trigger_rebuild: triggerRebuild,
      });
      return {
        ok: true,
        message: `Registered repository '${created.slug}' (#${created.id}).`,
      } satisfies ReposActionResult;
    }

    if (intent === "delete_repo") {
      const rid = parseIntStrict(formData.get("repo_id"), { min: 1 });
      if (rid === null) {
        return Response.json({ error: "Invalid repo_id." }, { status: 400 });
      }
      await client.deleteRepo(rid);
      return {
        ok: true,
        message: `Deleted repository #${rid}.`,
      } satisfies ReposActionResult;
    }

    if (intent === "bulk_import") {
      const rawManifest = String(formData.get("manifest") ?? "");
      const defaultTriggerRebuild = formData.get("trigger_rebuild") === "on";
      const overrideTriggerRebuild = formData.get("trigger_rebuild_override") === "1";
      const parsed = parseBulkReposInput(rawManifest, defaultTriggerRebuild, {
        overrideTriggerRebuild,
      });
      if (!parsed.ok) {
        return Response.json({ error: parsed.error }, { status: 400 });
      }
      const result = await client.bulkUpsertRepos(parsed.payload);
      const jobsNote =
        typeof result.jobs_enqueued === "number" && result.jobs_enqueued > 0
          ? `, ${result.jobs_enqueued} rebuild job(s) enqueued`
          : "";
      const summary = `Bulk import complete: ${result.created} created, ${result.updated} updated${jobsNote}.`;
      if (result.errors && result.errors.length > 0) {
        return {
          ok: true,
          warning: `${summary} ${result.errors.length} item(s) had warnings.`,
        } satisfies ReposActionResult;
      }
      return {
        ok: true,
        message: summary,
      } satisfies ReposActionResult;
    }

    return Response.json({ error: `Unsupported action: ${intent}` }, { status: 400 });
  } catch (err) {
    rethrowIfAuthError(err, request);
    const message = err instanceof ApiIndexError ? err.message : "Operation failed.";
    const errors = err instanceof ApiIndexError && err.errors?.length ? err.errors : undefined;
    return Response.json(
      { error: message, ...(errors ? { errors } : {}) },
      { status: err instanceof ApiIndexError ? err.status : 500 },
    );
  }
}

function RepoEditorSheet({
  repo,
  credentials,
  onSuccess,
  onClose,
}: {
  repo: AdminRepoItem | null;
  credentials: ForgeCredentialRecord[];
  onSuccess: (message: string) => void;
  onClose: () => void;
}) {
  const fetcher = useFetcher<ReposActionResult>();
  const isEdit = repo !== null;
  const initialDefaultBranch = repo?.default_branch ?? "main";
  const initialTrackedList =
    repo?.tracked_branches && repo.tracked_branches.length > 0
      ? repo.tracked_branches
      : [initialDefaultBranch];
  const isSingleDefaultTracked =
    initialTrackedList.length === 1 && initialTrackedList[0] === initialDefaultBranch;

  const initialAuthMode: RepoAuthMode =
    repo?.credential_profile_id != null
      ? "profile"
      : repo?.github_app_id != null
        ? "github_app"
        : repo?.token_env
          ? "pat"
          : isEdit
            ? "none"
            : "pat";
  const initialKeySource: "env" | "file" = repo?.github_app_private_key_file ? "file" : "env";

  const [forge, setForge] = useState<RepoForge>(repo?.forge ?? "github");
  const [authMode, setAuthMode] = useState<RepoAuthMode>(initialAuthMode);
  const [credentialProfileId, setCredentialProfileId] = useState<string>(
    repo?.credential_profile_id != null ? String(repo.credential_profile_id) : "",
  );
  const [defaultBranch, setDefaultBranch] = useState(initialDefaultBranch);
  const [trackedBranches, setTrackedBranches] = useState(initialTrackedList.join(", "));
  const [trackedEdited, setTrackedEdited] = useState(false);
  const [tokenEnv, setTokenEnv] = useState(repo ? (repo.token_env ?? "") : "GITHUB_TOKEN");
  const [appId, setAppId] = useState(
    repo?.github_app_id != null ? String(repo.github_app_id) : "",
  );
  const [installId, setInstallId] = useState(
    repo?.github_app_installation_id != null ? String(repo.github_app_installation_id) : "",
  );
  const [keySource, setKeySource] = useState<"env" | "file">(initialKeySource);
  const [keyEnv, setKeyEnv] = useState(repo?.github_app_private_key_env ?? "");
  const [keyFile, setKeyFile] = useState(repo?.github_app_private_key_file ?? "");
  const [webhookSecretEnv, setWebhookSecretEnv] = useState(
    repo ? (repo.webhook_secret_env ?? "") : "GITHUB_WEBHOOK_SECRET",
  );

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
      <SheetContent side="right" closeLabel="Close repository editor">
        <SheetHeader>
          <SheetTitle>
            <Database className="size-4" aria-hidden="true" />
            {isEdit ? `Edit Repository: ${repo.slug}` : "Add Indexed Repository"}
          </SheetTitle>
          <SheetDescription>
            Store HTTPS clone URLs, reusable credential profile IDs, uppercase environment variable
            names, or allowed mounted secret-file paths — never raw tokens or PEM keys.
          </SheetDescription>
        </SheetHeader>
        <SheetBody>
          {fetcher.data?.error && (
            <Alert variant="danger" role="alert">
              <AlertDescription>{fetcher.data.error}</AlertDescription>
            </Alert>
          )}
          <fetcher.Form method="post" action="/?index" className="flex flex-col gap-4">
            <input type="hidden" name="intent" value="save_repo" />
            {isEdit && <input type="hidden" name="repo_id" value={repo.id} />}
            <FieldGroup>
              <Field>
                <FieldLabel htmlFor="repo-slug">Repository Slug (owner/name)</FieldLabel>
                <Input
                  id="repo-slug"
                  name="slug"
                  defaultValue={repo?.slug ?? ""}
                  placeholder="acme/payments"
                  autoCorrect="off"
                  autoCapitalize="none"
                  spellCheck={false}
                  readOnly={isEdit}
                  required
                />
              </Field>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <Field>
                  <FieldLabel htmlFor="repo-forge">Git Forge</FieldLabel>
                  {isEdit && <input type="hidden" name="forge" value={forge} />}
                  <NativeSelect
                    id="repo-forge"
                    name={isEdit ? undefined : "forge"}
                    value={forge}
                    disabled={isEdit}
                    onChange={(e) => {
                      const next = e.target.value as RepoForge;
                      setForge(next);
                      if (next === "bare_git" && authMode === "profile") {
                        setAuthMode("pat");
                        setCredentialProfileId("");
                      } else if (next !== "github" && authMode === "github_app") {
                        setAuthMode("pat");
                      } else if (credentialProfileId) {
                        const stillValid = credentials.some(
                          (c) => String(c.id) === credentialProfileId && c.forge === next,
                        );
                        if (!stillValid) setCredentialProfileId("");
                      }
                      if (!isEdit) {
                        if (next === "gitlab") {
                          setTokenEnv("GITLAB_TOKEN");
                          setWebhookSecretEnv("GITLAB_WEBHOOK_TOKEN");
                        } else if (next === "github") {
                          setTokenEnv("GITHUB_TOKEN");
                          setWebhookSecretEnv("GITHUB_WEBHOOK_SECRET");
                        } else {
                          setTokenEnv("");
                          setWebhookSecretEnv("");
                        }
                      }
                    }}
                  >
                    <option value="github">GitHub</option>
                    <option value="gitlab">GitLab</option>
                    <option value="bare_git">Bare Git (HTTPS)</option>
                  </NativeSelect>
                  {isEdit && (
                    <FieldDescription>Forge cannot be changed after creation.</FieldDescription>
                  )}
                </Field>
                <Field>
                  <FieldLabel htmlFor="repo-branch">Default Branch</FieldLabel>
                  <Input
                    id="repo-branch"
                    name="default_branch"
                    className="font-mono text-xs"
                    autoCorrect="off"
                    autoCapitalize="none"
                    spellCheck={false}
                    value={defaultBranch}
                    onChange={(e) => {
                      const nextDefault = e.target.value;
                      setDefaultBranch(nextDefault);
                      if (!trackedEdited && isSingleDefaultTracked) {
                        setTrackedBranches(nextDefault.trim() || "main");
                      }
                    }}
                  />
                </Field>
              </div>
              <Field>
                <FieldLabel htmlFor="repo-tracked-branches">
                  Tracked Branches &amp; Glob Patterns
                </FieldLabel>
                <Input
                  id="repo-tracked-branches"
                  name="tracked_branches"
                  className="font-mono text-xs"
                  autoCorrect="off"
                  autoCapitalize="none"
                  spellCheck={false}
                  value={trackedBranches}
                  onChange={(e) => {
                    setTrackedEdited(true);
                    setTrackedBranches(e.target.value);
                  }}
                  placeholder="main, release/*"
                />
                <FieldDescription>
                  Comma-separated exact branch names or case-sensitive globs (e.g.{" "}
                  <code className="mono">main, release/*</code>; <code className="mono">*</code>{" "}
                  matches one segment, <code className="mono">**</code> spans slashes).
                </FieldDescription>
              </Field>
              <Field>
                <FieldLabel htmlFor="repo-clone-url">
                  Clone URL (HTTPS{forge === "bare_git" ? ", required" : ", optional"})
                </FieldLabel>
                <Input
                  id="repo-clone-url"
                  name="clone_url"
                  type="url"
                  className="font-mono text-xs"
                  autoCorrect="off"
                  autoCapitalize="none"
                  spellCheck={false}
                  defaultValue={repo?.clone_url ?? ""}
                  placeholder="https://github.com/acme/payments.git"
                  required={forge === "bare_git"}
                />
                <FieldDescription>
                  Use <code className="mono">https://</code> (or <code className="mono">http://</code>{" "}
                  for private/local hosts when allowlisted on <code className="mono">api-index</code>)
                  with zero embedded credentials.
                </FieldDescription>
              </Field>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <Field>
                  <FieldLabel htmlFor="repo-auth-mode">Authentication Mode</FieldLabel>
                  <NativeSelect
                    id="repo-auth-mode"
                    name="auth_mode"
                    value={authMode}
                    onChange={(e) => setAuthMode(e.target.value as RepoAuthMode)}
                  >
                    <option value="none">None (public repository)</option>
                    {forge !== "bare_git" && (
                      <option value="profile">Credential Profile (reusable)</option>
                    )}
                    <option value="pat">Inline PAT (token_env)</option>
                    {forge === "github" && (
                      <option value="github_app">Inline GitHub App</option>
                    )}
                  </NativeSelect>
                </Field>
                <Field>
                  <FieldLabel htmlFor="repo-webhook-env">Webhook Secret Env Var</FieldLabel>
                  <Input
                    id="repo-webhook-env"
                    name="webhook_secret_env"
                    className="font-mono text-xs"
                    autoCorrect="off"
                    autoCapitalize="none"
                    spellCheck={false}
                    value={webhookSecretEnv}
                    onChange={(e) => setWebhookSecretEnv(e.target.value)}
                    placeholder="GITHUB_WEBHOOK_SECRET"
                  />
                </Field>
              </div>

              {authMode === "profile" && (
                <Field>
                  <FieldLabel htmlFor="repo-credential-profile-id">
                    Credential Profile ({forge})
                  </FieldLabel>
                  <NativeSelect
                    id="repo-credential-profile-id"
                    name="credential_profile_id"
                    value={credentialProfileId}
                    onChange={(e) => setCredentialProfileId(e.target.value)}
                    required
                  >
                    <option value="">Select a {forge} credential profile…</option>
                    {repo?.credential_profile_id != null &&
                      repo.forge === forge &&
                      !matchingProfiles.some((p) => p.id === repo.credential_profile_id) && (
                        <option value={String(repo.credential_profile_id)}>
                          {repo.credential_profile_name ?? `#${repo.credential_profile_id}`}
                        </option>
                      )}
                    {matchingProfiles.map((profile) => (
                      <option key={profile.id} value={String(profile.id)}>
                        {profile.name} ({profile.auth_kind === "github_app" ? "GitHub App" : "PAT"})
                      </option>
                    ))}
                  </NativeSelect>
                  <FieldDescription>
                    Manage reusable profiles in{" "}
                    <Link to="/settings?tab=credentials" className="font-medium hover:underline">
                      Settings → Credentials
                    </Link>
                    . Conflicting inline fields are cleared automatically on save.
                  </FieldDescription>
                </Field>
              )}

              {authMode === "pat" && (
                <Field>
                  <FieldLabel htmlFor="repo-token-env">Git Token Env Var</FieldLabel>
                  <Input
                    id="repo-token-env"
                    name="token_env"
                    className="font-mono text-xs"
                    autoCorrect="off"
                    autoCapitalize="none"
                    spellCheck={false}
                    value={tokenEnv}
                    onChange={(e) => setTokenEnv(e.target.value)}
                    placeholder={forge === "gitlab" ? "GITLAB_TOKEN" : "GITHUB_TOKEN"}
                  />
                </Field>
              )}

              {authMode === "github_app" && forge === "github" && (
                <div className="flex flex-col gap-3 rounded-sm border border-border bg-secondary/40 p-3">
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                    <Field>
                      <FieldLabel htmlFor="repo-gh-app-id">GitHub App ID</FieldLabel>
                      <Input
                        id="repo-gh-app-id"
                        name="github_app_id"
                        type="number"
                        min={1}
                        className="font-mono text-xs"
                        value={appId}
                        onChange={(e) => setAppId(e.target.value)}
                        required
                      />
                    </Field>
                    <Field>
                      <FieldLabel htmlFor="repo-gh-inst-id">Installation ID</FieldLabel>
                      <Input
                        id="repo-gh-inst-id"
                        name="github_app_installation_id"
                        type="number"
                        min={1}
                        className="font-mono text-xs"
                        value={installId}
                        onChange={(e) => setInstallId(e.target.value)}
                        required
                      />
                    </Field>
                  </div>
                  <Field>
                    <FieldLabel htmlFor="repo-gh-key-source">Private Key Reference Type</FieldLabel>
                    <NativeSelect
                      id="repo-gh-key-source"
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
                      <FieldLabel htmlFor="repo-gh-key-env">Private Key Env Var</FieldLabel>
                      <Input
                        id="repo-gh-key-env"
                        name="github_app_private_key_env"
                        className="font-mono text-xs"
                        spellCheck={false}
                        value={keyEnv}
                        onChange={(e) => setKeyEnv(e.target.value)}
                        placeholder="GITHUB_APP_PRIVATE_KEY"
                        required
                      />
                    </Field>
                  ) : (
                    <Field>
                      <FieldLabel htmlFor="repo-gh-key-file">Private Key Secret File Path</FieldLabel>
                      <Input
                        id="repo-gh-key-file"
                        name="github_app_private_key_file"
                        className="font-mono text-xs"
                        spellCheck={false}
                        value={keyFile}
                        onChange={(e) => setKeyFile(e.target.value)}
                        placeholder="/run/secrets/eidos-factory/github-app.pem"
                        required
                      />
                    </Field>
                  )}
                </div>
              )}
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                <Field>
                  <FieldLabel htmlFor="repo-history-depth">History Depth</FieldLabel>
                  <Input
                    id="repo-history-depth"
                    name="history_depth"
                    type="number"
                    min={1}
                    max={100000}
                    className="font-mono text-xs"
                    defaultValue={repo?.history_depth ?? ""}
                    placeholder="Default"
                  />
                </Field>
                <Field>
                  <FieldLabel htmlFor="repo-max-snapshots">Max Snapshots</FieldLabel>
                  <Input
                    id="repo-max-snapshots"
                    name="max_snapshots"
                    type="number"
                    min={1}
                    max={100}
                    className="font-mono text-xs"
                    defaultValue={repo?.max_snapshots ?? ""}
                    placeholder="Default"
                  />
                </Field>
                <Field>
                  <FieldLabel htmlFor="repo-poll-interval">Poll Interval (s)</FieldLabel>
                  <Input
                    id="repo-poll-interval"
                    name="poll_interval_seconds"
                    type="number"
                    min={0}
                    max={86400}
                    className="font-mono text-xs"
                    defaultValue={repo?.poll_interval_seconds ?? ""}
                    placeholder="Default"
                  />
                </Field>
              </div>
              <Field>
                <FieldLabel htmlFor="repo-portal-enabled">Living Portal Hosting</FieldLabel>
                <NativeSelect
                  id="repo-portal-enabled"
                  name="portal_enabled"
                  defaultValue={
                    repo?.portal_enabled === true
                      ? "true"
                      : repo?.portal_enabled === false
                        ? "false"
                        : ""
                  }
                >
                  <option value="">Inherit global setting</option>
                  <option value="true">Enabled for this repository</option>
                  <option value="false">Disabled for this repository</option>
                </NativeSelect>
                <FieldDescription>
                  Builds static Eidos Portal HTML bundles to RustFS alongside snapshots.
                </FieldDescription>
              </Field>
              <div className="flex flex-wrap gap-4 pt-1">
                <label className="inline-flex cursor-pointer items-center gap-2 text-xs font-medium text-foreground">
                  <input
                    id="repo-index-enabled"
                    type="checkbox"
                    name="index_enabled"
                    defaultChecked={repo?.index_enabled ?? true}
                    className="accent-primary"
                  />
                  Index snapshots enabled
                </label>
                <label className="inline-flex cursor-pointer items-center gap-2 text-xs font-medium text-foreground">
                  <input
                    id="repo-enabled"
                    type="checkbox"
                    name="enabled"
                    defaultChecked={repo?.enabled ?? true}
                    className="accent-primary"
                  />
                  Repository enabled
                </label>
                {!isEdit && (
                  <label className="inline-flex cursor-pointer items-center gap-2 text-xs font-medium text-foreground">
                    <input
                      id="repo-trigger-rebuild"
                      type="checkbox"
                      name="trigger_rebuild"
                      defaultChecked
                      className="accent-primary"
                    />
                    Enqueue initial rebuild
                  </label>
                )}
              </div>
            </FieldGroup>

            <div className="flex items-center justify-end gap-2 border-t border-border pt-3">
              <Button type="button" variant="outline" size="sm" onClick={onClose}>
                Cancel
              </Button>
              <Button type="submit" variant="default" size="sm" disabled={busy}>
                {busy
                  ? isEdit
                    ? "Saving…"
                    : "Registering…"
                  : isEdit
                    ? "Save Repository"
                    : "Register Repository"}
              </Button>
            </div>
          </fetcher.Form>
        </SheetBody>
      </SheetContent>
    </Sheet>
  );
}

function BulkImportSheet({
  onSuccess,
  onClose,
}: {
  onSuccess: (message: string, kind?: "success" | "warning") => void;
  onClose: () => void;
}) {
  const fetcher = useFetcher<ReposActionResult>();
  const [manifest, setManifest] = useState("");
  const [triggerRebuild, setTriggerRebuild] = useState(true);
  const [overrideTriggerRebuild, setOverrideTriggerRebuild] = useState(false);
  const [fileError, setFileError] = useState<string | null>(null);
  const busy = fetcher.state !== "idle";

  const preview = useMemo(() => {
    if (!manifest.trim()) return null;
    return parseBulkReposInput(manifest, triggerRebuild, { overrideTriggerRebuild });
  }, [manifest, triggerRebuild, overrideTriggerRebuild]);

  useEffect(() => {
    if (preview && preview.ok && !overrideTriggerRebuild && preview.manifestTriggerRebuild !== undefined) {
      setTriggerRebuild(preview.manifestTriggerRebuild);
    }
  }, [preview, overrideTriggerRebuild]);

  useEffect(() => {
    if (fetcher.state === "idle" && fetcher.data?.ok) {
      if (fetcher.data.warning) {
        onSuccess(fetcher.data.warning, "warning");
      } else if (fetcher.data.message) {
        onSuccess(fetcher.data.message, "success");
      }
      onClose();
    }
  }, [fetcher.state, fetcher.data, onSuccess, onClose]);

  const handleFileChange = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const inputEl = e.target;
    const file = inputEl.files?.[0];
    if (!file) return;
    try {
      if (file.size > MAX_BULK_FILE_BYTES) {
        setFileError(
          `Selected file '${file.name}' (${formatBytes(file.size)}) exceeds the ${formatBytes(MAX_BULK_FILE_BYTES)} bulk import limit.`,
        );
        return;
      }
      setFileError(null);
      const text = await file.text();
      setManifest(text);
      setOverrideTriggerRebuild(false);
    } finally {
      inputEl.value = "";
    }
  };

  return (
    <Sheet open onOpenChange={(open) => !open && onClose()}>
      <SheetContent side="right" closeLabel="Close bulk import modal">
        <SheetHeader>
          <SheetTitle>
            <Upload className="size-4" aria-hidden="true" />
            Bulk Repository Import (JSON / YAML)
          </SheetTitle>
          <SheetDescription>
            Upsert up to {MAX_BULK_REPOS} repositories in one atomic{" "}
            <code className="mono">POST /v1/admin/repos/bulk</code> request. HTTPS clone URLs (or
            allowlisted private/local HTTP), env-var references, and allowed GitHub App secret-file
            references only.
          </SheetDescription>
        </SheetHeader>
        <SheetBody>
          {fileError && (
            <Alert variant="danger" role="alert" id="bulk-import-file-error">
              <AlertDescription>{fileError}</AlertDescription>
            </Alert>
          )}
          {fetcher.data?.error && (
            <Alert variant="danger" role="alert" id="bulk-import-server-error">
              <AlertDescription className="flex flex-col gap-2">
                <span>{fetcher.data.error}</span>
                {fetcher.data.errors && fetcher.data.errors.length > 0 && (
                  <ul
                    id="bulk-import-item-errors"
                    className="m-0 flex list-disc flex-col gap-1 pl-4 text-xs"
                  >
                    {fetcher.data.errors.map((item, idx) => (
                      <li key={`${item.index ?? idx}-${item.slug ?? ""}`}>
                        <span className="mono font-semibold">
                          {typeof item.index === "number"
                            ? `Item #${item.index + 1}`
                            : `Item #${idx + 1}`}
                          {item.slug ? ` (${item.slug})` : ""}:
                        </span>{" "}
                        {item.error}
                      </li>
                    ))}
                  </ul>
                )}
              </AlertDescription>
            </Alert>
          )}
          <div className="flex flex-wrap items-center gap-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => {
                setFileError(null);
                setOverrideTriggerRebuild(false);
                setManifest(SAMPLE_BULK_JSON);
              }}
            >
              Load JSON Example
            </Button>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => {
                setFileError(null);
                setOverrideTriggerRebuild(false);
                setManifest(SAMPLE_BULK_YAML);
              }}
            >
              Load YAML Example
            </Button>
            <label className="inline-flex min-h-7 cursor-pointer items-center gap-1.5 rounded-sm border border-input bg-card px-2.5 py-1 text-xs font-medium text-foreground hover:bg-accent focus-within:outline-2 focus-within:outline-offset-2 focus-within:outline-ring">
              <FileUp className="size-3.5" aria-hidden="true" />
              <span>Load File</span>
              <input
                id="bulk-import-file-input"
                type="file"
                accept=".json,.yaml,.yml,application/json,text/yaml"
                className="sr-only"
                onChange={handleFileChange}
              />
            </label>
          </div>

          <fetcher.Form method="post" action="/?index" className="flex flex-col gap-4">
            <input type="hidden" name="intent" value="bulk_import" />
            {overrideTriggerRebuild && (
              <input type="hidden" name="trigger_rebuild_override" value="1" />
            )}
            <FieldGroup>
              <Field data-invalid={preview && !preview.ok ? true : undefined}>
                <FieldLabel htmlFor="bulk-import-manifest">
                  Repositories Manifest (JSON or YAML)
                </FieldLabel>
                <Textarea
                  id="bulk-import-manifest"
                  name="manifest"
                  rows={14}
                  className="font-mono text-xs leading-relaxed"
                  placeholder="Paste JSON array, { repos: [...] }, or YAML list of repositories…"
                  spellCheck={false}
                  value={manifest}
                  onChange={(e) => setManifest(e.target.value)}
                  aria-invalid={preview && !preview.ok ? true : undefined}
                  required
                />
                {preview && preview.ok && (
                  <FieldDescription className="text-success">
                    Validated {preview.payload.repos.length}{" "}
                    {preview.payload.repos.length === 1 ? "repository" : "repositories"} ready to import
                    {preview.payload.trigger_rebuild ? " (will enqueue rebuilds)." : " (no rebuilds enqueued)."}
                  </FieldDescription>
                )}
                {preview && !preview.ok && (
                  <FieldDescription className="text-destructive" role="alert">
                    {preview.error}
                  </FieldDescription>
                )}
              </Field>

              <label className="inline-flex min-h-6 cursor-pointer items-center gap-2 text-xs font-medium text-foreground">
                <input
                  id="bulk-trigger-rebuild"
                  type="checkbox"
                  name="trigger_rebuild"
                  checked={triggerRebuild}
                  onChange={(e) => {
                    setOverrideTriggerRebuild(true);
                    setTriggerRebuild(e.target.checked);
                  }}
                  className="size-4 accent-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
                />
                Enqueue initial snapshot rebuild jobs for imported repositories
              </label>
            </FieldGroup>

            <div className="flex items-center justify-end gap-2 border-t border-border pt-3">
              <Button type="button" variant="outline" size="sm" onClick={onClose}>
                Cancel
              </Button>
              <Button
                id="bulk-import-submit-btn"
                type="submit"
                variant="default"
                size="sm"
                disabled={busy || !preview || !preview.ok}
              >
                <Upload data-icon="inline-start" aria-hidden="true" />
                {busy
                  ? "Importing…"
                  : preview && preview.ok
                    ? `Import ${preview.payload.repos.length} Repo${preview.payload.repos.length === 1 ? "" : "s"}`
                    : "Import Repositories"}
              </Button>
            </div>
          </fetcher.Form>
        </SheetBody>
      </SheetContent>
    </Sheet>
  );
}

function snapshotHasPortal(snap: SnapshotRecord | null | undefined): boolean {
  return Boolean(snap?.has_portal ?? (snap?.portal_prefix && snap.portal_prefix.trim()));
}

function buildPortalOpenHref(
  repoId: number,
  branch?: string | null,
  sha?: string | null,
): string {
  const qs = new URLSearchParams();
  if (branch) qs.set("branch", branch);
  if (sha) qs.set("sha", sha);
  const suffix = qs.toString();
  return suffix ? `/repos/${repoId}/portal?${suffix}` : `/repos/${repoId}/portal`;
}

function RepoPortalHistorySheet({
  repo,
  portalEnabled,
  serverNowMs,
  onClose,
}: {
  repo: AdminRepoItem;
  portalEnabled: boolean;
  serverNowMs: number;
  onClose: () => void;
}) {
  const fetcher = useFetcher<RepoSnapshotsResponse & { error?: string }>();
  const [branchFilter, setBranchFilter] = useState("");
  const [portalsOnly, setPortalsOnly] = useState(false);
  const [discoveredBranches, setDiscoveredBranches] = useState<string[]>([]);
  const lastRequestedRef = useRef("");

  const requestUrl = useMemo(() => {
    const qs = new URLSearchParams({ limit: "50" });
    if (branchFilter) qs.set("branch", branchFilter);
    if (portalsOnly) qs.set("has_portal", "true");
    return `/repos/${repo.id}/snapshots?${qs.toString()}`;
  }, [repo.id, branchFilter, portalsOnly]);

  useEffect(() => {
    if (lastRequestedRef.current === requestUrl) return;
    lastRequestedRef.current = requestUrl;
    fetcher.load(requestUrl);
  }, [requestUrl, fetcher]);

  useEffect(() => {
    const items = fetcher.data?.items;
    if (!Array.isArray(items) || items.length === 0) return;
    setDiscoveredBranches((prev) => {
      const nextSet = new Set(prev);
      let changed = false;
      for (const item of items) {
        if (item.branch && !nextSet.has(item.branch)) {
          nextSet.add(item.branch);
          changed = true;
        }
      }
      return changed ? Array.from(nextSet) : prev;
    });
  }, [fetcher.data]);

  const branchOptions = useMemo(() => {
    const names = new Set<string>();
    if (repo.default_branch) names.add(repo.default_branch);
    for (const pat of repo.tracked_branches ?? []) {
      if (pat && !pat.includes("*") && !pat.includes("?")) {
        names.add(pat);
      }
    }
    for (const snap of repo.branch_snapshots ?? []) {
      if (snap.branch) names.add(snap.branch);
    }
    for (const br of discoveredBranches) {
      if (br) names.add(br);
    }
    return Array.from(names).sort((a, b) => {
      if (a === repo.default_branch) return -1;
      if (b === repo.default_branch) return 1;
      return a.localeCompare(b);
    });
  }, [repo.default_branch, repo.tracked_branches, repo.branch_snapshots, discoveredBranches]);

  const items = fetcher.data?.items ?? [];
  const loading = fetcher.state === "loading";
  const errorMsg = loading ? null : (fetcher.data?.error ?? null);

  return (
    <Sheet open onOpenChange={(open) => !open && onClose()}>
      <SheetContent side="right" closeLabel="Close portal history drawer">
        <SheetHeader>
          <SheetTitle>
            <History className="size-4" aria-hidden="true" />
            Portal History · <span className="mono">{repo.slug}</span>
          </SheetTitle>
          <SheetDescription>
            Browse retained snapshots across branches and launch commit-pinned Eidos Portals.
          </SheetDescription>
        </SheetHeader>
        <SheetBody aria-busy={loading}>
          <div className="flex flex-wrap items-center gap-3">
            <Field className="min-w-[180px] flex-1">
              <FieldLabel htmlFor={`history-branch-${repo.id}`} className="sr-only">
                Filter snapshots by branch
              </FieldLabel>
              <NativeSelect
                id={`history-branch-${repo.id}`}
                aria-label="Filter snapshots by branch"
                className="h-8 text-xs"
                value={branchFilter}
                onChange={(e) => setBranchFilter(e.target.value)}
              >
                <option value="">All branches</option>
                {branchOptions.map((br) => (
                  <option key={br} value={br}>
                    {br}
                  </option>
                ))}
              </NativeSelect>
            </Field>
            <label className="inline-flex cursor-pointer items-center gap-2 text-xs font-medium text-foreground">
              <input
                id={`history-portals-only-${repo.id}`}
                type="checkbox"
                checked={portalsOnly}
                onChange={(e) => setPortalsOnly(e.target.checked)}
                className="accent-primary"
              />
              Portals only
            </label>
          </div>

          {!repo.enabled && (
            <Alert variant="warning" role="status">
              <AlertTriangle />
              <AlertDescription>
                Repository is disabled. Re-enable it before launching portal bundles.
              </AlertDescription>
            </Alert>
          )}
          {repo.enabled && !portalEnabled && (
            <Alert variant="warning" role="status">
              <AlertTriangle />
              <AlertDescription>
                Portal hosting is disabled for this repository. Enable it in Settings or repository
                options to launch portals.
              </AlertDescription>
            </Alert>
          )}
          {errorMsg && (
            <Alert variant="danger" role="alert">
              <AlertTriangle />
              <AlertDescription className="flex flex-wrap items-center justify-between gap-2">
                <span>{errorMsg}</span>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => {
                    lastRequestedRef.current = requestUrl;
                    fetcher.load(requestUrl);
                  }}
                >
                  Retry
                </Button>
              </AlertDescription>
            </Alert>
          )}

          {loading && items.length > 0 && (
            <div
              className="flex items-center gap-2 text-xs text-muted-foreground"
              role="status"
            >
              <Loader2 className="size-3.5 animate-spin" aria-hidden="true" />
              Loading snapshots…
            </div>
          )}

          {loading && items.length === 0 ? (
            <div
              className="flex items-center justify-center gap-2 py-8 text-xs text-muted-foreground"
              role="status"
            >
              <Loader2 className="size-4 animate-spin" aria-hidden="true" />
              Loading snapshots…
            </div>
          ) : items.length === 0 && !errorMsg ? (
            <Empty>
              <EmptyDescription>
                No retained snapshots match the selected filters.
              </EmptyDescription>
            </Empty>
          ) : (
            <div
              className={
                loading
                  ? "pointer-events-none flex flex-col gap-2 opacity-60"
                  : "flex flex-col gap-2"
              }
              aria-disabled={loading || undefined}
            >
              {items.map((item) => {
                const canOpen = repo.enabled && portalEnabled && item.has_portal;
                const portalState = item.has_portal
                  ? "live"
                  : item.portal_warning
                    ? "warning"
                    : "none";
                return (
                  <div
                    key={item.id}
                    className="flex flex-col gap-1.5 rounded-sm border border-border bg-secondary/40 p-3"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <code
                          className="mono rounded-sm bg-secondary px-1.5 py-0.5 text-xs font-semibold text-foreground"
                          title={item.commit_sha}
                        >
                          {shortHash(item.commit_sha, 8)}
                        </code>
                        <Badge variant="neutral" className="mono text-[10.5px]">
                          {item.branch}
                        </Badge>
                        {item.is_latest && <Badge variant="success">latest</Badge>}
                        {item.has_embeddings && (
                          <Badge variant="info">
                            <Cpu />
                            embeddings
                          </Badge>
                        )}
                        <Badge
                          variant={
                            portalState === "live"
                              ? "info"
                              : portalState === "warning"
                                ? "warning"
                                : "neutral"
                          }
                        >
                          portal: {portalState}
                        </Badge>
                      </div>
                      {canOpen ? (
                        <Button asChild variant="outline" size="sm">
                          <a
                            href={buildPortalOpenHref(repo.id, item.branch, item.commit_sha)}
                            target="_blank"
                            rel="noopener noreferrer"
                            aria-label={`Open Portal for ${item.branch} @ ${shortHash(item.commit_sha, 8)}`}
                            tabIndex={loading ? -1 : undefined}
                            aria-disabled={loading || undefined}
                          >
                            <ExternalLink data-icon="inline-start" />
                            Open Portal
                          </a>
                        </Button>
                      ) : item.has_portal ? (
                        <span className="text-[11px] text-muted-foreground">
                          {!repo.enabled ? "repo paused" : "portal off"}
                        </span>
                      ) : null}
                    </div>
                    <div className="mono text-[11px] text-muted-foreground">
                      Built {formatRelativeAge(item.built_at, serverNowMs)} · schema{" "}
                      {item.schema_version}
                      {item.portal_built_at
                        ? ` · portal ${formatRelativeAge(item.portal_built_at, serverNowMs)}`
                        : ""}
                    </div>
                    {item.portal_warning && (
                      <div
                        className="inline-flex items-center gap-1 text-[11.5px] text-warning"
                        role="status"
                      >
                        <AlertTriangle className="size-3 shrink-0" aria-hidden="true" />
                        {item.portal_warning}
                      </div>
                    )}
                  </div>
                );
              })}
              {!loading && items.length === 50 && (
                <p className="m-0 pt-1 text-[11.5px] text-muted-foreground" role="status">
                  Showing newest 50 snapshots — filter by branch to narrow
                </p>
              )}
            </div>
          )}
        </SheetBody>
      </SheetContent>
    </Sheet>
  );
}

function BranchRebuildButton({
  repo,
  branch,
  hasActiveJob,
  onFeedback,
}: {
  repo: AdminRepoItem;
  branch: string;
  hasActiveJob: boolean;
  onFeedback: (kind: "success" | "danger", text: string) => void;
}) {
  const fetcher = useFetcher<ReposActionResult>();
  const lastDataRef = useRef<ReposActionResult | undefined>(undefined);
  const busy = fetcher.state !== "idle" || hasActiveJob;

  useEffect(() => {
    if (fetcher.state === "idle" && fetcher.data && fetcher.data !== lastDataRef.current) {
      lastDataRef.current = fetcher.data;
      if (fetcher.data.error) onFeedback("danger", fetcher.data.error);
      else if (fetcher.data.message) onFeedback("success", fetcher.data.message);
    }
  }, [fetcher.state, fetcher.data, onFeedback]);

  return (
    <Button
      type="button"
      variant="ghost"
      size="icon-sm"
      aria-label={`Rebuild ${repo.slug} branch ${branch}`}
      title={`Rebuild ${branch}`}
      disabled={!repo.enabled || !repo.index_enabled || busy}
      onClick={() => {
        const fd = new FormData();
        fd.set("intent", "rebuild_repo");
        fd.set("repo_id", String(repo.id));
        fd.set("branch", branch);
        fetcher.submit(fd, { method: "post", action: "/?index" });
      }}
    >
      {busy ? (
        <Loader2 className="size-3 animate-spin" aria-hidden="true" />
      ) : (
        <RefreshCw className="size-3" aria-hidden="true" />
      )}
    </Button>
  );
}

function RepoRowActionControls({
  repo,
  defaultPortalLive,
  hasActiveDefaultJob,
  onOpenHistory,
  onEdit,
  onFeedback,
}: {
  repo: AdminRepoItem;
  defaultPortalLive: boolean;
  hasActiveDefaultJob: boolean;
  onOpenHistory: () => void;
  onEdit: () => void;
  onFeedback: (kind: "success" | "danger", text: string) => void;
}) {
  const rebuildFetcher = useFetcher<ReposActionResult>();
  const deleteFetcher = useFetcher<ReposActionResult>();
  const lastRebuildDataRef = useRef<ReposActionResult | undefined>(undefined);
  const lastDeleteDataRef = useRef<ReposActionResult | undefined>(undefined);

  useEffect(() => {
    if (
      rebuildFetcher.state === "idle" &&
      rebuildFetcher.data &&
      rebuildFetcher.data !== lastRebuildDataRef.current
    ) {
      lastRebuildDataRef.current = rebuildFetcher.data;
      if (rebuildFetcher.data.error) onFeedback("danger", rebuildFetcher.data.error);
      else if (rebuildFetcher.data.message) onFeedback("success", rebuildFetcher.data.message);
    }
  }, [rebuildFetcher.state, rebuildFetcher.data, onFeedback]);

  useEffect(() => {
    if (
      deleteFetcher.state === "idle" &&
      deleteFetcher.data &&
      deleteFetcher.data !== lastDeleteDataRef.current
    ) {
      lastDeleteDataRef.current = deleteFetcher.data;
      if (deleteFetcher.data.error) onFeedback("danger", deleteFetcher.data.error);
      else if (deleteFetcher.data.message) onFeedback("success", deleteFetcher.data.message);
    }
  }, [deleteFetcher.state, deleteFetcher.data, onFeedback]);

  const isRebuildingDefault = rebuildFetcher.state !== "idle" || hasActiveDefaultJob;
  const isDeleting = deleteFetcher.state !== "idle";

  return (
    <div className="flex flex-wrap items-center gap-1.5">
      {defaultPortalLive && (
        <Button asChild variant="outline" size="sm">
          <a
            id={`open-portal-${repo.id}-link`}
            href={`/repos/${repo.id}/portal`}
            target="_blank"
            rel="noopener noreferrer"
          >
            <ExternalLink data-icon="inline-start" aria-hidden="true" />
            Open Portal
          </a>
        </Button>
      )}
      <Button
        id={`portal-history-${repo.id}-btn`}
        type="button"
        variant="outline"
        size="sm"
        aria-label={`Portal history for ${repo.slug}`}
        title={`Browse snapshots and portals for ${repo.slug}`}
        onClick={onOpenHistory}
      >
        <History data-icon="inline-start" aria-hidden="true" />
        History
      </Button>
      <Button
        id={`rebuild-repo-${repo.id}-btn`}
        type="button"
        variant="outline"
        size="sm"
        disabled={!repo.enabled || !repo.index_enabled || isRebuildingDefault || isDeleting}
        onClick={() => {
          const fd = new FormData();
          fd.set("intent", "rebuild_repo");
          fd.set("repo_id", String(repo.id));
          rebuildFetcher.submit(fd, { method: "post", action: "/?index" });
        }}
      >
        {isRebuildingDefault ? (
          <Loader2 data-icon="inline-start" className="animate-spin" aria-hidden="true" />
        ) : (
          <RefreshCw data-icon="inline-start" aria-hidden="true" />
        )}
        {isRebuildingDefault ? "Queued…" : "Rebuild Now"}
      </Button>
      <Button
        type="button"
        variant="ghost"
        size="icon-sm"
        disabled={isDeleting}
        aria-label={`Edit repository ${repo.slug}`}
        title={`Edit ${repo.slug}`}
        onClick={onEdit}
      >
        <Pencil aria-hidden="true" />
      </Button>
      <ConfirmActionButton
        id={`delete-repo-${repo.id}-btn`}
        triggerAriaLabel={`Delete repository ${repo.slug}`}
        triggerTitle={`Delete ${repo.slug}`}
        triggerIcon={<Trash2 aria-hidden="true" />}
        variant="ghost"
        size="icon-sm"
        disabled={isDeleting}
        dialogTitle={`Delete repository '${repo.slug}'?`}
        dialogDescription="Removes this repository, its queued jobs, and snapshot metadata from PostgreSQL."
        confirmLabel="Delete Repository"
        onConfirm={() => {
          const fd = new FormData();
          fd.set("intent", "delete_repo");
          fd.set("repo_id", String(repo.id));
          deleteFetcher.submit(fd, { method: "post", action: "/?index" });
        }}
      />
    </div>
  );
}

export default function ReposOverviewPage({ loaderData }: Route.ComponentProps) {
  const { repos, total, credentials = [], page, pageSize, filters, settings, serverNowMs } = loaderData;
  const { overview } = useOutletContext<ConsoleOutletContext>();
  const [, setSearchParams] = useSearchParams();

  const [banner, setBanner] = useState<{
    kind: "success" | "warning" | "danger";
    text: string;
  } | null>(null);
  const [repoDialog, setRepoDialog] = useState<"new" | AdminRepoItem | null>(null);
  const [bulkOpen, setBulkOpen] = useState(false);
  const [historyRepoId, setHistoryRepoId] = useState<number | null>(null);
  const historyRepo = useMemo(
    () => (historyRepoId === null ? null : (repos.find((r) => r.id === historyRepoId) ?? null)),
    [repos, historyRepoId],
  );
  const [selectedSnippetRepoId, setSelectedSnippetRepoId] = useState<string>(
    String(repos[0]?.id ?? ""),
  );

  const reposHeadingId = useId();
  const snippetsHeadingId = useId();

  useEffect(() => {
    if (repos.length > 0 && !repos.some((r) => String(r.id) === selectedSnippetRepoId)) {
      setSelectedSnippetRepoId(String(repos[0]?.id ?? ""));
    }
  }, [repos, selectedSnippetRepoId]);

  const handleRowFeedback = useCallback((kind: "success" | "danger", text: string) => {
    setBanner({ kind, text });
  }, []);

  const effectiveSettings = settings ?? overview?.settings ?? null;
  const publicBaseUrl = resolvePublicApiBaseUrl(effectiveSettings?.public_api_url);
  const snippetRepo =
    repos.find((r) => String(r.id) === selectedSnippetRepoId) ?? repos[0] ?? null;
  const eidosYamlSnippet = buildEidosYamlSnippet(
    effectiveSettings?.public_api_url,
    snippetRepo?.id ?? null,
  );
  const devPullSnippet = buildDeveloperPullSnippet();
  const githubWebhookUrl = `${publicBaseUrl}/webhooks/github`;
  const gitlabWebhookUrl = `${publicBaseUrl}/webhooks/gitlab`;

  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const isOutOfRangePage = page > totalPages && page > 1;
  const hasFilters = Boolean(filters.q || filters.forge || filters.enabled);

  const goToPage = (nextPage: number) => {
    const next = new URLSearchParams();
    if (filters.q) next.set("q", filters.q);
    if (filters.forge) next.set("forge", filters.forge);
    if (filters.enabled) next.set("enabled", filters.enabled);
    if (nextPage > 1) next.set("page", String(nextPage));
    setSearchParams(next);
  };

  return (
    <>
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="m-0 text-[21px] font-semibold tracking-[-0.02em] text-foreground">
            Repositories &amp; Snapshots
          </h1>
          <p className="m-0 mt-1 text-[13px] text-ink-secondary">
            Manage indexed repositories, RustFS/S3 snapshots, bulk JSON/YAML onboarding, and
            developer CLI sync configuration.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            id="bulk-import-open-btn"
            type="button"
            variant="outline"
            size="sm"
            onClick={() => setBulkOpen(true)}
          >
            <Upload data-icon="inline-start" />
            Bulk Import
          </Button>
          <Button
            id="add-repo-btn"
            type="button"
            variant="default"
            size="sm"
            onClick={() => setRepoDialog("new")}
          >
            <Plus data-icon="inline-start" />
            Add Repository
          </Button>
        </div>
      </div>

      {banner && (
        <Alert
          id="repos-feedback"
          variant={banner.kind}
          role={banner.kind === "danger" ? "alert" : "status"}
        >
          {banner.kind === "success" ? <CheckCircle2 /> : <AlertTriangle />}
          <AlertDescription>{banner.text}</AlertDescription>
        </Alert>
      )}

      {/* Overview Telemetry KPI Strip */}
      <section
        className="grid grid-cols-[repeat(auto-fit,minmax(200px,1fr))] gap-3"
        aria-label="Platform overview metrics"
      >
        <Card>
          <CardContent className="flex min-w-0 flex-col gap-1 px-4 py-3.5">
            <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
              Indexed Repositories
            </span>
            <span className="mono text-2xl font-semibold leading-tight tracking-[-0.02em] text-foreground">
              {overview ? `${formatNumber(overview.repos_indexed)} / ${formatNumber(overview.repos_total)}` : formatNumber(total)}
            </span>
            <span className="text-xs text-ink-secondary">
              {overview
                ? `${formatNumber(overview.repos_enabled)} enabled for sync`
                : "Registered repositories"}
            </span>
          </CardContent>
        </Card>

        <Card>
          <CardContent className="flex min-w-0 flex-col gap-1.5 px-4 py-3.5">
            <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
              Object Storage &amp; Snapshots
            </span>
            <div className="flex flex-wrap items-center gap-2">
              <span className="mono text-2xl font-semibold leading-tight tracking-[-0.02em] text-foreground">
                {overview ? formatNumber(overview.snapshots_total) : "—"}
              </span>
              {overview?.storage && (
                <StatusBadge
                  value={overview.storage.healthy ? "healthy" : "degraded"}
                  label={
                    overview.storage.backend === "s3"
                      ? overview.storage.healthy
                        ? "rustfs / s3"
                        : "s3 degraded"
                      : overview.storage.healthy
                        ? "filesystem"
                        : "fs degraded"
                  }
                />
              )}
            </div>
            <span
              className="mono truncate text-xs text-ink-secondary"
              title={overview?.storage?.error ?? overview?.storage?.bucket ?? undefined}
            >
              {overview?.storage?.error
                ? overview.storage.error
                : overview?.storage?.bucket
                  ? `bucket: ${overview.storage.bucket}`
                  : "Immutable zstd + gzip snapshots"}
            </span>
          </CardContent>
        </Card>

        <Card>
          <CardContent className="flex min-w-0 flex-col gap-1.5 px-4 py-3.5">
            <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
              Index Job Queue
            </span>
            <div className="flex flex-wrap items-center gap-1.5">
              <Badge variant="info">{overview?.jobs_running ?? 0} running</Badge>
              <Badge variant="warning">{overview?.jobs_queued ?? 0} queued</Badge>
              {(overview?.jobs_failed ?? 0) > 0 && (
                <Badge variant="danger">{overview?.jobs_failed} failed</Badge>
              )}
            </div>
            <Link to="/jobs" className="text-xs font-medium text-primary hover:underline">
              Inspect job queue →
            </Link>
          </CardContent>
        </Card>

        <Card>
          <CardContent className="flex min-w-0 flex-col gap-1.5 px-4 py-3.5">
            <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
              Warm Embeddings (`svc-embed`)
            </span>
            <div className="flex flex-wrap items-center gap-1.5">
              <StatusBadge
                value={
                  !overview?.embed_service?.enabled
                    ? "disabled"
                    : overview.embed_service.ready
                      ? "ready"
                      : "warming"
                }
                label={
                  !overview?.embed_service?.enabled
                    ? "disabled"
                    : overview.embed_service.ready
                      ? "ready"
                      : overview.embed_service.healthy
                        ? "warming"
                        : "degraded"
                }
              />
              {overview?.embed_service?.embedding_dim && (
                <Badge variant="neutral">{overview.embed_service.embedding_dim}d</Badge>
              )}
            </div>
            <span
              className="mono truncate text-xs text-ink-secondary"
              title={overview?.embed_service?.error ?? overview?.embed_service?.model_id ?? undefined}
            >
              {overview?.embed_service?.error
                ? overview.embed_service.error
                : overview?.embed_service?.model_id ?? "Harrier ONNX worker pool"}
            </span>
          </CardContent>
        </Card>
      </section>

      {/* Multi-Repo Table (100+ repos ready with search, filter, and pagination) */}
      <Card>
        <CardHeader>
          <CardTitle id={reposHeadingId}>
            <Server />
            Registered Repositories ({formatNumber(total)})
          </CardTitle>
          <CardAction>
            <Badge variant="success">
              <Shield />
              Env-var refs only
            </Badge>
          </CardAction>
        </CardHeader>

        <div className="border-b border-border px-4 py-2.5">
          <Form
            key={`repo-filters-${filters.q}-${filters.forge}-${filters.enabled}`}
            method="get"
            className="flex flex-wrap items-center gap-2"
          >
            <Field className="min-w-[210px] flex-1 max-w-[340px]">
              <FieldLabel htmlFor="repo-search-q" className="sr-only">
                Search repositories
              </FieldLabel>
              <Input
                id="repo-search-q"
                name="q"
                type="search"
                className="h-8 font-mono text-xs"
                placeholder="Search slug, branch, or URL…"
                defaultValue={filters.q}
                spellCheck={false}
              />
            </Field>
            <Field className="w-[140px]">
              <FieldLabel htmlFor="repo-filter-forge" className="sr-only">
                Filter by forge
              </FieldLabel>
              <NativeSelect
                id="repo-filter-forge"
                name="forge"
                className="h-8 text-xs"
                defaultValue={filters.forge}
              >
                <option value="">All Forges</option>
                <option value="github">GitHub</option>
                <option value="gitlab">GitLab</option>
                <option value="bare_git">Bare Git</option>
              </NativeSelect>
            </Field>
            <Field className="w-[140px]">
              <FieldLabel htmlFor="repo-filter-enabled" className="sr-only">
                Filter by status
              </FieldLabel>
              <NativeSelect
                id="repo-filter-enabled"
                name="enabled"
                className="h-8 text-xs"
                defaultValue={filters.enabled}
              >
                <option value="">All Statuses</option>
                <option value="true">Enabled Only</option>
                <option value="false">Disabled Only</option>
              </NativeSelect>
            </Field>
            <Button type="submit" size="sm" variant="default">
              <Search data-icon="inline-start" />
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

        <TableContainer tabIndex={0} role="region" aria-labelledby={reposHeadingId}>
          {repos.length === 0 ? (
            <Empty>
              <EmptyDescription>
                {isOutOfRangePage
                  ? total > 0
                    ? `Page ${page} is out of range (${formatNumber(total)} total across ${totalPages} ${totalPages === 1 ? "page" : "pages"}).`
                    : `Page ${page} is empty.`
                  : hasFilters
                    ? "No repositories match the current search or filter criteria."
                    : "No repositories registered yet. Add a repository or use Bulk Import (JSON/YAML) to onboard repositories."}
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
                  <TableHead>ID</TableHead>
                  <TableHead>Repository</TableHead>
                  <TableHead>Indexing</TableHead>
                  <TableHead>Env Refs</TableHead>
                  <TableHead>Latest Snapshot</TableHead>
                  <TableHead>Actions</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {repos.map((repo) => {
                  const snap = repo.latest_snapshot ?? null;
                  const activeJobs =
                    repo.active_jobs && repo.active_jobs.length > 0
                      ? repo.active_jobs
                      : repo.active_job
                        ? [repo.active_job]
                        : [];
                  const activeJobByBranch = new Map<string, IndexJobRecord>();
                  for (const job of activeJobs) {
                    const jobBranch = job.branch || repo.default_branch;
                    const existing = activeJobByBranch.get(jobBranch);
                    if (!existing || (job.status === "running" && existing.status !== "running")) {
                      activeJobByBranch.set(jobBranch, job);
                    }
                  }
                  const branchSnaps =
                    repo.branch_snapshots && repo.branch_snapshots.length > 0
                      ? repo.branch_snapshots
                      : snap
                        ? [snap]
                        : [];
                  const trackedList =
                    repo.tracked_branches && repo.tracked_branches.length > 0
                      ? repo.tracked_branches
                      : [repo.default_branch];
                  const showTrackedSummary =
                    trackedList.length > 1 || trackedList[0] !== repo.default_branch;
                  const defaultActiveJob = activeJobByBranch.get(repo.default_branch) ?? null;
                  const hasActiveDefaultJob =
                    defaultActiveJob !== null &&
                    (defaultActiveJob.status === "running" ||
                      defaultActiveJob.status === "queued");
                  const extraActiveJobs = activeJobs.filter(
                    (job) => !branchSnaps.some((s) => s.branch === (job.branch || repo.default_branch)),
                  );

                  const effDepth =
                    repo.history_depth ?? effectiveSettings?.default_history_depth ?? 500;
                  const effMaxSnaps =
                    repo.max_snapshots ?? effectiveSettings?.default_max_snapshots ?? 5;
                  const effPoll =
                    repo.poll_interval_seconds ??
                    effectiveSettings?.default_poll_interval_seconds ??
                    300;
                  const effPortalEnabled =
                    repo.portal_enabled ?? effectiveSettings?.portal_enabled ?? false;
                  const defaultPortalLive = Boolean(
                    repo.enabled && effPortalEnabled && snapshotHasPortal(snap),
                  );
                  const portalLive = Boolean(
                    repo.enabled &&
                      effPortalEnabled &&
                      (snapshotHasPortal(snap) || branchSnaps.some((s) => snapshotHasPortal(s))),
                  );

                  return (
                    <TableRow key={repo.id}>
                      <TableCell className="mono text-xs text-muted-foreground">
                        #{repo.id}
                      </TableCell>
                      <TableCell>
                        <div className="flex flex-col gap-0.5">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="mono font-semibold text-foreground">{repo.slug}</span>
                            {!repo.enabled && <Badge variant="danger">disabled</Badge>}
                          </div>
                          <span className="mono text-xs text-muted-foreground">
                            {repo.forge} · {repo.default_branch}
                          </span>
                          {showTrackedSummary && (
                            <span
                              className="mono text-[11px] text-ink-secondary"
                              title={`Tracked branches: ${trackedList.join(", ")}`}
                            >
                              tracks: {trackedList.join(", ")}
                            </span>
                          )}
                        </div>
                      </TableCell>
                      <TableCell>
                        <div className="flex flex-col gap-1">
                          <div className="flex flex-wrap items-center gap-1">
                            <Badge
                              variant={repo.index_enabled ? "success" : "neutral"}
                              className="w-fit"
                            >
                              {repo.index_enabled ? "enabled" : "paused"}
                            </Badge>
                            {effPortalEnabled && (
                              <Badge variant={portalLive ? "info" : "neutral"} className="w-fit">
                                {portalLive ? "portal live" : !repo.enabled ? "portal paused" : "portal pending"}
                              </Badge>
                            )}
                          </div>
                          <span className="mono text-[11px] text-muted-foreground">
                            depth {effDepth} · max {effMaxSnaps} · poll {effPoll}s
                          </span>
                        </div>
                      </TableCell>
                      <TableCell>
                        <div className="flex flex-col gap-0.5 font-mono text-[11.5px] text-ink-secondary">
                          {repo.credential_profile_id != null ? (
                            <Badge variant="info" className="w-fit font-mono text-[11px]">
                              Profile: {repo.credential_profile_name ?? `#${repo.credential_profile_id}`}
                              {repo.credential_profile_auth_kind
                                ? ` (${repo.credential_profile_auth_kind === "github_app" ? "GitHub App" : "PAT"})`
                                : ""}
                            </Badge>
                          ) : repo.github_app_id != null ? (
                            <>
                              <Badge variant="info" className="w-fit font-mono text-[11px]">
                                GitHub App #{repo.github_app_id}
                                {repo.github_app_installation_id != null
                                  ? ` (inst #${repo.github_app_installation_id})`
                                  : ""}
                              </Badge>
                              {(repo.github_app_private_key_env ||
                                repo.github_app_private_key_file) && (
                                <span
                                  className="max-w-[240px] truncate text-[11px] text-muted-foreground"
                                  title={
                                    repo.github_app_private_key_env ??
                                    repo.github_app_private_key_file ??
                                    undefined
                                  }
                                >
                                  {repo.github_app_private_key_env
                                    ? `key env: ${repo.github_app_private_key_env}`
                                    : `key file: ${repo.github_app_private_key_file}`}
                                </span>
                              )}
                            </>
                          ) : (
                            <span>token: {repo.token_env ?? "—"}</span>
                          )}
                          <span>webhook: {repo.webhook_secret_env ?? "—"}</span>
                        </div>
                      </TableCell>
                      <TableCell>
                        <div className="flex flex-col gap-1">
                          {branchSnaps.length === 0 ? (
                            <div className="flex flex-wrap items-center gap-1.5">
                              <span className="mono text-xs text-muted-foreground">
                                No snapshot
                              </span>
                              {typeof repo.snapshot_count === "number" && (
                                <Badge variant="neutral">
                                  {repo.snapshot_count} snap{repo.snapshot_count === 1 ? "" : "s"}
                                </Badge>
                              )}
                              {activeJobs.map((job) => {
                                const jobBranch = job.branch ?? "";
                                const showBranchInLabel =
                                  Boolean(jobBranch) &&
                                  (activeJobs.length > 1 || jobBranch !== repo.default_branch);
                                const baseLabel =
                                  job.status === "running" ? "building" : job.status;
                                return (
                                  <StatusBadge
                                    key={job.id}
                                    value={job.status}
                                    label={
                                      showBranchInLabel ? `${baseLabel} ${jobBranch}` : baseLabel
                                    }
                                  />
                                );
                              })}
                            </div>
                          ) : (
                            branchSnaps.map((brSnap, idx) => {
                              const isDefaultRow = brSnap.branch === repo.default_branch;
                              const branchPortalLive = Boolean(
                                repo.enabled && effPortalEnabled && snapshotHasPortal(brSnap),
                              );
                              const branchActiveJob = activeJobByBranch.get(brSnap.branch) ?? null;
                              const hasBranchActiveJob =
                                branchActiveJob !== null &&
                                (branchActiveJob.status === "running" ||
                                  branchActiveJob.status === "queued");
                              return (
                                <div key={`${repo.id}:${brSnap.branch}`} className="flex flex-col gap-0.5">
                                  <div className="flex flex-wrap items-center gap-1.5">
                                    {(branchSnaps.length > 1 || !isDefaultRow) && (
                                      <Badge variant="neutral" className="mono text-[10.5px]">
                                        {brSnap.branch}
                                      </Badge>
                                    )}
                                    <code
                                      className="mono rounded-sm bg-secondary px-1.5 py-0.5 text-xs font-semibold text-foreground"
                                      title={`${brSnap.branch} @ ${brSnap.commit_sha}`}
                                    >
                                      {shortHash(brSnap.commit_sha, 8)}
                                    </code>
                                    {idx === 0 && typeof repo.snapshot_count === "number" && (
                                      <Badge variant="neutral">
                                        {repo.snapshot_count} snap{repo.snapshot_count === 1 ? "" : "s"}
                                      </Badge>
                                    )}
                                    {brSnap.has_embeddings && (
                                      <Badge variant="info">
                                        <Cpu />
                                        embeddings
                                      </Badge>
                                    )}
                                    {branchActiveJob && (
                                      <StatusBadge
                                        value={branchActiveJob.status}
                                        label={
                                          branchActiveJob.status === "running"
                                            ? "building"
                                            : branchActiveJob.status
                                        }
                                      />
                                    )}
                                    {!isDefaultRow && branchPortalLive && (
                                      <Button asChild variant="ghost" size="icon-sm">
                                        <a
                                          id={`open-portal-${repo.id}-${brSnap.id}-link`}
                                          href={buildPortalOpenHref(
                                            repo.id,
                                            brSnap.branch,
                                            brSnap.commit_sha,
                                          )}
                                          target="_blank"
                                          rel="noopener noreferrer"
                                          aria-label={`Open portal for ${repo.slug} branch ${brSnap.branch}`}
                                          title={`Open portal (${brSnap.branch} @ ${shortHash(brSnap.commit_sha, 8)})`}
                                        >
                                          <ExternalLink className="size-3" />
                                        </a>
                                      </Button>
                                    )}
                                    {!isDefaultRow && (
                                      <BranchRebuildButton
                                        repo={repo}
                                        branch={brSnap.branch}
                                        hasActiveJob={hasBranchActiveJob}
                                        onFeedback={handleRowFeedback}
                                      />
                                    )}
                                  </div>
                                  <span className="mono text-[11px] text-muted-foreground">
                                    Built {formatRelativeAge(brSnap.built_at, serverNowMs)} ·{" "}
                                    {formatBytes(brSnap.zstd_bytes)} zstd
                                    {brSnap.schema_version ? ` · schema ${brSnap.schema_version}` : ""}
                                  </span>
                                  {brSnap.embedding_warning && (
                                    <span
                                      className="inline-flex items-center gap-1 text-[11.5px] text-warning"
                                      role="status"
                                    >
                                      <AlertTriangle className="size-3 shrink-0" aria-hidden="true" />
                                      {brSnap.embedding_warning}
                                    </span>
                                  )}
                                  {brSnap.portal_warning && (
                                    <span
                                      className="inline-flex items-center gap-1 text-[11.5px] text-warning"
                                      role="status"
                                    >
                                      <AlertTriangle className="size-3 shrink-0" aria-hidden="true" />
                                      {brSnap.portal_warning}
                                    </span>
                                  )}
                                </div>
                              );
                            })
                          )}
                          {branchSnaps.length > 0 && extraActiveJobs.length > 0 && (
                            <div className="flex flex-wrap items-center gap-1.5">
                              {extraActiveJobs.map((job) => {
                                const jobBranch = job.branch || repo.default_branch;
                                const baseLabel =
                                  job.status === "running" ? "building" : job.status;
                                return (
                                  <StatusBadge
                                    key={job.id}
                                    value={job.status}
                                    label={`${baseLabel} ${jobBranch}`}
                                  />
                                );
                              })}
                            </div>
                          )}
                          {activeJobs
                            .filter((job) => Boolean(job.error_message))
                            .map((job) => (
                              <span
                                key={`err-${job.id}`}
                                className="inline-flex items-center gap-1 text-[11.5px] font-medium text-destructive"
                                role="alert"
                              >
                                <AlertTriangle className="size-3 shrink-0" aria-hidden="true" />
                                {job.error_message}
                              </span>
                            ))}
                        </div>
                      </TableCell>
                      <TableCell>
                        <RepoRowActionControls
                          repo={repo}
                          defaultPortalLive={defaultPortalLive}
                          hasActiveDefaultJob={hasActiveDefaultJob}
                          onOpenHistory={() => setHistoryRepoId(repo.id)}
                          onEdit={() => setRepoDialog(repo)}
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

        {(totalPages > 1 || page > 1) && (
          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border px-4 py-2.5 text-xs text-muted-foreground">
            <span className="mono">
              Page {page} of {totalPages} ({formatNumber(total)} total)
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

      {/* Developer CLI Setup & Webhook Snippets */}
      <Card>
        <CardHeader>
          <CardTitle id={snippetsHeadingId}>
            <Terminal />
            Developer CLI Setup &amp; Push Webhooks
          </CardTitle>
          <CardDescription>
            Configure <code className="mono">eidos/eidos.yaml</code> with a repo-scoped read token
            from <Link to="/tokens">API Tokens</Link>.
          </CardDescription>
        </CardHeader>
        <CardContent className="grid grid-cols-1 gap-5 min-[1025px]:grid-cols-2">
          <div className="flex flex-col gap-3">
            {repos.length > 0 && (
              <Field>
                <FieldLabel htmlFor="snippet-repo-select">Target Repository</FieldLabel>
                <NativeSelect
                  id="snippet-repo-select"
                  value={selectedSnippetRepoId}
                  onChange={(e) => setSelectedSnippetRepoId(e.target.value)}
                >
                  {repos.map((r) => (
                    <option key={r.id} value={String(r.id)}>
                      #{r.id} — {r.slug} ({r.forge})
                    </option>
                  ))}
                </NativeSelect>
              </Field>
            )}

            <div className="flex flex-col gap-1.5">
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-semibold text-foreground">
                  1. Configure <code className="mono">eidos/eidos.yaml</code>
                </span>
                <CopySnippetButton
                  id="copy-eidos-yaml-btn"
                  text={eidosYamlSnippet}
                  ariaLabel="Copy eidos/eidos.yaml snippet"
                />
              </div>
              <pre
                id="snippet-eidos-yaml"
                tabIndex={0}
                className="m-0 overflow-x-auto rounded-sm border border-border bg-secondary p-3 font-mono text-xs leading-relaxed text-foreground"
              >
                <code>{eidosYamlSnippet}</code>
              </pre>
            </div>
          </div>

          <div className="flex flex-col gap-3">
            <div className="flex flex-col gap-1.5">
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-semibold text-foreground">
                  2. Export scoped read token &amp; pull snapshot
                </span>
                <CopySnippetButton
                  id="copy-dev-pull-btn"
                  text={devPullSnippet}
                  ariaLabel="Copy developer export and pull commands"
                />
              </div>
              <pre
                id="snippet-dev-pull"
                tabIndex={0}
                className="m-0 overflow-x-auto rounded-sm border border-border bg-secondary p-3 font-mono text-xs leading-relaxed text-foreground"
              >
                <code>{devPullSnippet}</code>
              </pre>
              <p className="m-0 text-[11.5px] text-muted-foreground">
                Mint a least-privilege <code className="mono">read</code> token in{" "}
                <Link to="/tokens" className="font-medium hover:underline">
                  API Tokens
                </Link>{" "}
                — never distribute admin tokens to developer workstations.
              </p>
            </div>

            <Separator />

            <div className="flex flex-col gap-2">
              <div className="flex items-center gap-1.5 text-xs font-semibold text-foreground">
                <Webhook className="size-3.5 text-primary" aria-hidden="true" />
                Direct Push Webhook Endpoints
              </div>
              <div className="flex flex-col gap-2 rounded-sm border border-border bg-secondary p-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="min-w-0 flex-1">
                    <div className="text-[11px] font-semibold uppercase tracking-[0.05em] text-muted-foreground">
                      GitHub (<code className="mono">push</code> event)
                    </div>
                    <code className="mono block truncate text-xs text-foreground">
                      {githubWebhookUrl}
                    </code>
                  </div>
                  <CopySnippetButton
                    id="copy-github-webhook-btn"
                    text={githubWebhookUrl}
                    ariaLabel="Copy GitHub push webhook URL"
                  />
                </div>
                <Separator />
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="min-w-0 flex-1">
                    <div className="text-[11px] font-semibold uppercase tracking-[0.05em] text-muted-foreground">
                      GitLab (<code className="mono">Push Hook</code> event)
                    </div>
                    <code className="mono block truncate text-xs text-foreground">
                      {gitlabWebhookUrl}
                    </code>
                  </div>
                  <CopySnippetButton
                    id="copy-gitlab-webhook-btn"
                    text={gitlabWebhookUrl}
                    ariaLabel="Copy GitLab push webhook URL"
                  />
                </div>
              </div>
            </div>
          </div>
        </CardContent>
      </Card>

      {repoDialog !== null && (
        <RepoEditorSheet
          key={repoDialog === "new" ? "new" : repoDialog.id}
          repo={repoDialog === "new" ? null : repoDialog}
          credentials={credentials}
          onSuccess={(message) => setBanner({ kind: "success", text: message })}
          onClose={() => setRepoDialog(null)}
        />
      )}

      {bulkOpen && (
        <BulkImportSheet
          onSuccess={(text, kind = "success") => setBanner({ kind, text })}
          onClose={() => setBulkOpen(false)}
        />
      )}

      {historyRepo !== null && (
        <RepoPortalHistorySheet
          key={historyRepo.id}
          repo={historyRepo}
          portalEnabled={Boolean(
            historyRepo.portal_enabled ?? effectiveSettings?.portal_enabled ?? false,
          )}
          serverNowMs={serverNowMs}
          onClose={() => setHistoryRepoId(null)}
        />
      )}
    </>
  );
}
