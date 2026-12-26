import {
  AlertTriangle,
  Check,
  CheckCircle2,
  Copy,
  Cpu,
  Database,
  Loader2,
  Pencil,
  Plus,
  RefreshCw,
  Server,
  Settings,
  Shield,
  Terminal,
  Trash2,
  Webhook,
} from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import { Form, useActionData, useFetcher, useNavigation } from "react-router";

import type { Route } from "./+types/remote-index";
import { ConfirmActionButton } from "~/components/ConfirmActionButton";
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
import { ConsoleApiError, createConsoleApiClient } from "~/lib/api.server";
import { formatRelativeAge, shortHash } from "~/lib/format";
import { requireOperatorSession } from "~/lib/session.server";
import type {
  AllowedSecretsPayload,
  DeploymentMode,
  RemoteIndexRepoItem,
} from "~/lib/types";
import { parseIntStrict } from "~/lib/validation";

const DEFAULT_PUBLIC_INDEX_URL = "http://localhost:8081";

export const meta: Route.MetaFunction = () => [
  { title: "Remote Index — Eidos Factory Console" },
  {
    name: "description",
    content:
      "Manage multi-repo Eidos index snapshots, warm Harrier ONNX embeddings, webhooks, and developer pull configs.",
  },
];

export function resolvePublicIndexBaseUrl(publicUrl: string | null | undefined): string {
  const cleaned = (publicUrl || "").trim().replace(/\/+$/, "");
  return cleaned || DEFAULT_PUBLIC_INDEX_URL;
}

export function buildEidosYamlSnippet(
  publicUrl: string | null | undefined,
  repoId: number | null | undefined,
): string {
  const baseUrl = resolvePublicIndexBaseUrl(publicUrl);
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
    'export EIDOS_INDEX_REMOTE_TOKEN="<INDEX_READ_TOKEN>"',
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
  const session = await requireOperatorSession(request);
  const client = createConsoleApiClient({ actor: session.actor });
  const [remoteIndex, allowedSecrets] = await Promise.all([
    client.getRemoteIndex(),
    client.getAllowedSecrets().catch(
      (): AllowedSecretsPayload => ({
        restricted: false,
        allowed_env_names: [],
        max_concurrency_ceiling: null,
      }),
    ),
  ]);

  return {
    remoteIndex,
    allowedSecrets,
    serverNowMs: Date.now(),
  };
}

interface RemoteIndexActionResult {
  ok?: boolean;
  message?: string;
  warning?: string;
  error?: string;
}

export async function action({ request }: Route.ActionArgs) {
  const session = await requireOperatorSession(request);
  const formData = await request.formData();
  const intent = String(formData.get("intent") || "").trim();
  const client = createConsoleApiClient({ actor: session.actor });

  try {
    if (intent === "sync_now") {
      await client.syncRemoteIndex();
      return {
        ok: true,
        message: "Synced repository and remote index configuration to index-service.",
      } satisfies RemoteIndexActionResult;
    }

    if (intent === "update_settings") {
      const historyDepth = parseIntStrict(formData.get("history_depth"), {
        min: 1,
        max: 100_000,
      });
      const maxSnapshots = parseIntStrict(formData.get("max_snapshots"), {
        min: 1,
        max: 100,
      });
      const pollIntervalSeconds = parseIntStrict(formData.get("poll_interval_seconds"), {
        min: 0,
        max: 86_400,
      });
      if (historyDepth === null) {
        return Response.json(
          { error: "history_depth must be an integer between 1 and 100000." },
          { status: 400 },
        );
      }
      if (maxSnapshots === null) {
        return Response.json(
          { error: "max_snapshots must be an integer between 1 and 100." },
          { status: 400 },
        );
      }
      if (pollIntervalSeconds === null) {
        return Response.json(
          { error: "poll_interval_seconds must be an integer between 0 and 86400." },
          { status: 400 },
        );
      }
      const rawMode = String(formData.get("deployment_mode") || "").trim();
      let deploymentMode: DeploymentMode | undefined;
      if (rawMode) {
        if (rawMode !== "full" && rawMode !== "index_only") {
          return Response.json(
            { error: "deployment_mode must be 'full' or 'index_only'." },
            { status: 400 },
          );
        }
        deploymentMode = rawMode;
      }

      const enableEmbeddings = formData.get("enable_embeddings") === "on";
      const publicUrl = String(formData.get("public_url") || "").trim() || null;

      const res = await client.updateRemoteIndexSettings({
        enable_embeddings: enableEmbeddings,
        history_depth: historyDepth,
        max_snapshots: maxSnapshots,
        poll_interval_seconds: pollIntervalSeconds,
        public_url: publicUrl,
        ...(deploymentMode ? { deployment_mode: deploymentMode } : {}),
      });

      if (res.sync.synced) {
        return {
          ok: true,
          message: "Updated remote index settings and synced configuration to index-service.",
        } satisfies RemoteIndexActionResult;
      }
      if (res.sync.configured && res.sync.error) {
        return {
          ok: true,
          warning: `Settings saved in PostgreSQL, but index-service sync failed: ${res.sync.error}`,
        } satisfies RemoteIndexActionResult;
      }
      return {
        ok: true,
        message: "Updated remote index settings in PostgreSQL.",
      } satisfies RemoteIndexActionResult;
    }

    if (intent === "rebuild_repo") {
      const repoId = parseIntStrict(formData.get("repo_id"), { min: 1 });
      if (repoId === null) {
        return Response.json({ error: "Invalid repo_id." }, { status: 400 });
      }
      const sha = String(formData.get("sha") || "").trim() || undefined;
      const branch = String(formData.get("branch") || "").trim() || undefined;
      const res = await client.rebuildRemoteIndexRepo(repoId, {
        ...(sha ? { sha } : {}),
        ...(branch ? { branch } : {}),
        wait: false,
      });
      return {
        ok: true,
        message: `Snapshot rebuild ${res.status} for repository #${res.repo_id}.`,
      } satisfies RemoteIndexActionResult;
    }

    if (intent === "save_repo") {
      const idRaw = String(formData.get("repo_id") || "").trim();
      const isEdit = Boolean(idRaw);
      const slug = String(formData.get("slug") || "").trim();
      const forgeRaw = String(formData.get("forge") || "github").trim();
      if (forgeRaw !== "github" && forgeRaw !== "gitlab" && forgeRaw !== "bare_git") {
        return Response.json(
          { error: "forge must be github, gitlab, or bare_git." },
          { status: 400 },
        );
      }
      const forge: "github" | "gitlab" | "bare_git" = forgeRaw;
      const defaultBranch = String(formData.get("default_branch") || "main").trim() || "main";
      const cloneUrl = String(formData.get("clone_url") || "").trim() || null;
      const tokenEnv = String(formData.get("token_env") || "").trim() || null;
      const webhookSecretEnv = String(formData.get("webhook_secret_env") || "").trim() || null;
      const apiBaseUrl = String(formData.get("api_base_url") || "").trim() || null;
      const enabled = formData.get("enabled") === "on";
      const indexEnabled = formData.get("index_enabled") === "on";

      const depthParsed = parseOptionalIntField(formData.get("index_history_depth"), {
        min: 1,
        max: 100_000,
      });
      if (!depthParsed.ok) {
        return Response.json(
          { error: "index_history_depth must be blank or an integer between 1 and 100000." },
          { status: 400 },
        );
      }
      const maxSnapParsed = parseOptionalIntField(formData.get("index_max_snapshots"), {
        min: 1,
        max: 100,
      });
      if (!maxSnapParsed.ok) {
        return Response.json(
          { error: "index_max_snapshots must be blank or an integer between 1 and 100." },
          { status: 400 },
        );
      }

      if (!isEdit && !slug.includes("/")) {
        return Response.json(
          { error: "Repository slug must use 'owner/name' format." },
          { status: 400 },
        );
      }

      const payload = {
        ...(isEdit ? {} : { slug }),
        forge,
        default_branch: defaultBranch,
        clone_url: cloneUrl,
        token_env: tokenEnv,
        webhook_secret_env: webhookSecretEnv,
        api_base_url: apiBaseUrl,
        enabled,
        index_enabled: indexEnabled,
        index_history_depth: depthParsed.value,
        index_max_snapshots: maxSnapParsed.value,
      };

      if (isEdit) {
        const rid = parseIntStrict(idRaw, { min: 1 });
        if (rid === null) {
          return Response.json({ error: "Invalid repo_id." }, { status: 400 });
        }
        await client.updateRepo(rid, payload);
        return {
          ok: true,
          message: `Updated repository #${rid} and synced index configuration.`,
        } satisfies RemoteIndexActionResult;
      }

      await client.createRepo(payload);
      return {
        ok: true,
        message: `Registered repository '${slug}' and synced index configuration.`,
      } satisfies RemoteIndexActionResult;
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
      } satisfies RemoteIndexActionResult;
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

function legacyCopyText(text: string): boolean {
  if (typeof document === "undefined") return false;
  const previousFocus = document.activeElement as HTMLElement | null;
  const field = document.createElement("textarea");
  field.value = text;
  field.setAttribute("readonly", "");
  field.style.cssText = "position:fixed;inset-block-start:0;opacity:0";
  document.body.append(field);
  field.select();
  try {
    return typeof document.execCommand === "function" && document.execCommand("copy");
  } catch {
    return false;
  } finally {
    field.remove();
    previousFocus?.focus?.({ preventScroll: true });
  }
}

function CopySnippetButton({
  text,
  ariaLabel,
  id,
}: {
  text: string;
  ariaLabel: string;
  id?: string;
}) {
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
  const [statusMessage, setStatusMessage] = useState("");
  const lastAnnouncementRef = useRef("");
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) clearTimeout(timerRef.current);
    };
  }, []);

  const handleCopy = async () => {
    if (timerRef.current !== null) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }

    let ok = false;
    try {
      if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
        ok = true;
      } else {
        ok = legacyCopyText(text);
      }
    } catch {
      ok = legacyCopyText(text);
    }

    let msg = ok ? "Copied" : "Copy failed";
    if (msg === lastAnnouncementRef.current) {
      msg += "\u00A0";
    }
    lastAnnouncementRef.current = msg;
    setState(ok ? "copied" : "failed");
    setStatusMessage(msg);

    timerRef.current = setTimeout(() => {
      setState("idle");
      setStatusMessage("");
      timerRef.current = null;
    }, 2000);
  };

  return (
    <span className="inline-flex items-center gap-1.5">
      <Button
        id={id}
        type="button"
        variant="outline"
        size="sm"
        className="min-h-7 min-w-7 px-2 text-xs"
        aria-label={ariaLabel}
        data-copied={state === "copied" ? "" : undefined}
        data-failed={state === "failed" ? "" : undefined}
        onClick={handleCopy}
      >
        {state === "copied" ? (
          <Check className="size-3.5 text-success" aria-hidden="true" />
        ) : state === "failed" ? (
          <AlertTriangle className="size-3.5 text-destructive" aria-hidden="true" />
        ) : (
          <Copy className="size-3.5" aria-hidden="true" />
        )}
        <span>Copy</span>
      </Button>
      <span
        role="status"
        className={
          state === "idle"
            ? "pointer-events-none text-[11px] font-medium opacity-0 transition-opacity"
            : state === "copied"
              ? "text-[11px] font-medium text-success opacity-100 transition-opacity"
              : "text-[11px] font-medium text-destructive opacity-100 transition-opacity"
        }
      >
        {statusMessage}
      </span>
    </span>
  );
}

function RepoEditorSheet({
  repo,
  allowedSecrets,
  onSuccess,
  onClose,
}: {
  repo: RemoteIndexRepoItem | null;
  allowedSecrets: AllowedSecretsPayload;
  onSuccess: (message: string) => void;
  onClose: () => void;
}) {
  const fetcher = useFetcher<RemoteIndexActionResult>();
  const isEdit = repo !== null;
  const [forge, setForge] = useState<"github" | "gitlab" | "bare_git">(repo?.forge ?? "github");
  const [tokenEnv, setTokenEnv] = useState(
    repo ? (repo.token_env ?? "") : "GITHUB_TOKEN",
  );
  const [webhookSecretEnv, setWebhookSecretEnv] = useState(
    repo ? (repo.webhook_secret_env ?? "") : "GITHUB_WEBHOOK_SECRET",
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
      <SheetContent side="right" closeLabel="Close repository editor">
        <SheetHeader>
          <SheetTitle>
            <Database className="size-4" aria-hidden="true" />
            {isEdit ? `Edit Repository: ${repo.slug}` : "Add Indexed Repository"}
          </SheetTitle>
          <SheetDescription>
            Store repository metadata and environment variable names only — never raw tokens or
            webhook secrets.
          </SheetDescription>
        </SheetHeader>
        <SheetBody>
          {fetcher.data?.error && (
            <Alert variant="danger" role="alert">
              <AlertDescription>{fetcher.data.error}</AlertDescription>
            </Alert>
          )}
          <fetcher.Form method="post" action="/index" className="flex flex-col gap-4">
            <input type="hidden" name="intent" value="save_repo" />
            {isEdit && <input type="hidden" name="repo_id" value={repo.id} />}
            <FieldGroup>
              <Field>
                <FieldLabel htmlFor="ri-repo-slug">Repository Slug (owner/name)</FieldLabel>
                <Input
                  id="ri-repo-slug"
                  name="slug"
                  defaultValue={repo?.slug ?? ""}
                  placeholder="org/service"
                  autoCorrect="off"
                  autoCapitalize="none"
                  spellCheck={false}
                  readOnly={isEdit}
                  required
                />
              </Field>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <Field>
                  <FieldLabel htmlFor="ri-repo-forge">Git Forge</FieldLabel>
                  <NativeSelect
                    id="ri-repo-forge"
                    name="forge"
                    value={forge}
                    onChange={(e) => {
                      const next = e.target.value as "github" | "gitlab" | "bare_git";
                      setForge(next);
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
                    <option value="bare_git">Bare Git</option>
                  </NativeSelect>
                </Field>
                <Field>
                  <FieldLabel htmlFor="ri-repo-branch">Default Branch</FieldLabel>
                  <Input
                    id="ri-repo-branch"
                    name="default_branch"
                    className="font-mono text-xs"
                    autoCorrect="off"
                    autoCapitalize="none"
                    spellCheck={false}
                    defaultValue={repo?.default_branch ?? "main"}
                  />
                </Field>
              </div>
              <Field>
                <FieldLabel htmlFor="ri-repo-clone-url">Clone URL (HTTPS)</FieldLabel>
                <Input
                  id="ri-repo-clone-url"
                  name="clone_url"
                  className="font-mono text-xs"
                  autoCorrect="off"
                  autoCapitalize="none"
                  spellCheck={false}
                  defaultValue={repo?.clone_url ?? ""}
                  placeholder="https://github.com/org/service.git"
                />
              </Field>
              <Field>
                <FieldLabel htmlFor="ri-repo-api-base">API Base URL (Optional self-hosted)</FieldLabel>
                <Input
                  id="ri-repo-api-base"
                  name="api_base_url"
                  className="font-mono text-xs"
                  autoCorrect="off"
                  autoCapitalize="none"
                  spellCheck={false}
                  defaultValue={repo?.api_base_url ?? ""}
                  placeholder="https://gitlab.example.com/api/v4"
                />
              </Field>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <Field>
                  <FieldLabel htmlFor="ri-repo-token-env">Git Token Env Var Name</FieldLabel>
                  <Input
                    id="ri-repo-token-env"
                    name="token_env"
                    className="font-mono text-xs"
                    autoCorrect="off"
                    autoCapitalize="none"
                    spellCheck={false}
                    value={tokenEnv}
                    onChange={(e) => setTokenEnv(e.target.value)}
                    placeholder="GITHUB_TOKEN"
                  />
                  {allowedSecrets.restricted && (
                    <FieldDescription>
                      Allowlist: {allowedSecrets.allowed_env_names.join(", ") || "none"}
                    </FieldDescription>
                  )}
                </Field>
                <Field>
                  <FieldLabel htmlFor="ri-repo-webhook-env">
                    Webhook Secret Env Var Name
                  </FieldLabel>
                  <Input
                    id="ri-repo-webhook-env"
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
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <Field>
                  <FieldLabel htmlFor="ri-repo-history-depth">
                    History Depth Override (Optional)
                  </FieldLabel>
                  <Input
                    id="ri-repo-history-depth"
                    name="index_history_depth"
                    type="number"
                    min={1}
                    max={100000}
                    className="font-mono text-xs"
                    defaultValue={repo?.index_history_depth ?? ""}
                    placeholder="Use global default"
                  />
                </Field>
                <Field>
                  <FieldLabel htmlFor="ri-repo-max-snapshots">
                    Max Snapshots Override (Optional)
                  </FieldLabel>
                  <Input
                    id="ri-repo-max-snapshots"
                    name="index_max_snapshots"
                    type="number"
                    min={1}
                    max={100}
                    className="font-mono text-xs"
                    defaultValue={repo?.index_max_snapshots ?? ""}
                    placeholder="Use global default"
                  />
                </Field>
              </div>
              <div className="flex flex-wrap gap-4 pt-1">
                <label className="inline-flex cursor-pointer items-center gap-2 text-xs font-medium text-foreground">
                  <input
                    id="ri-repo-index-enabled"
                    type="checkbox"
                    name="index_enabled"
                    defaultChecked={repo?.index_enabled ?? true}
                    className="accent-primary"
                  />
                  Index snapshots enabled
                </label>
                <label className="inline-flex cursor-pointer items-center gap-2 text-xs font-medium text-foreground">
                  <input
                    id="ri-repo-enabled"
                    type="checkbox"
                    name="enabled"
                    defaultChecked={repo?.enabled ?? true}
                    className="accent-primary"
                  />
                  Repository enabled
                </label>
              </div>
            </FieldGroup>

            <div className="flex items-center justify-end gap-2 border-t border-border pt-3">
              <Button type="button" variant="outline" size="sm" onClick={onClose}>
                Cancel
              </Button>
              <Button type="submit" size="sm" disabled={busy}>
                {busy
                  ? isEdit
                    ? "Saving…"
                    : "Adding…"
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

export default function RemoteIndexPage({ loaderData }: Route.ComponentProps) {
  const { remoteIndex, allowedSecrets, serverNowMs } = loaderData;
  const actionData = useActionData<RemoteIndexActionResult>();
  const navigation = useNavigation();
  const syncFetcher = useFetcher<RemoteIndexActionResult>();
  const rebuildFetcher = useFetcher<RemoteIndexActionResult>();
  const deleteFetcher = useFetcher<RemoteIndexActionResult>();

  const [banner, setBanner] = useState<{ kind: "success" | "warning" | "danger"; text: string } | null>(
    null,
  );
  const [repoDialog, setRepoDialog] = useState<"new" | RemoteIndexRepoItem | null>(null);
  const [selectedSnippetRepoId, setSelectedSnippetRepoId] = useState<string>(
    String(remoteIndex.repos[0]?.id ?? ""),
  );

  const settingsHeadingId = useId();
  const reposHeadingId = useId();

  useEffect(() => {
    if (
      remoteIndex.repos.length > 0 &&
      !remoteIndex.repos.some((r) => String(r.id) === selectedSnippetRepoId)
    ) {
      setSelectedSnippetRepoId(String(remoteIndex.repos[0]?.id ?? ""));
    }
  }, [remoteIndex.repos, selectedSnippetRepoId]);

  useEffect(() => {
    if (!actionData) return;
    if (actionData.error) setBanner({ kind: "danger", text: actionData.error });
    else if (actionData.warning) setBanner({ kind: "warning", text: actionData.warning });
    else if (actionData.message) setBanner({ kind: "success", text: actionData.message });
  }, [actionData]);

  useEffect(() => {
    if (syncFetcher.state === "idle" && syncFetcher.data) {
      if (syncFetcher.data.error) setBanner({ kind: "danger", text: syncFetcher.data.error });
      else if (syncFetcher.data.message)
        setBanner({ kind: "success", text: syncFetcher.data.message });
    }
  }, [syncFetcher.state, syncFetcher.data]);

  useEffect(() => {
    if (rebuildFetcher.state === "idle" && rebuildFetcher.data) {
      if (rebuildFetcher.data.error) setBanner({ kind: "danger", text: rebuildFetcher.data.error });
      else if (rebuildFetcher.data.message)
        setBanner({ kind: "success", text: rebuildFetcher.data.message });
    }
  }, [rebuildFetcher.state, rebuildFetcher.data]);

  useEffect(() => {
    if (deleteFetcher.state === "idle" && deleteFetcher.data) {
      if (deleteFetcher.data.error) setBanner({ kind: "danger", text: deleteFetcher.data.error });
      else if (deleteFetcher.data.message)
        setBanner({ kind: "success", text: deleteFetcher.data.message });
    }
  }, [deleteFetcher.state, deleteFetcher.data]);

  const settingsBusy = navigation.state === "submitting";
  const syncBusy = syncFetcher.state !== "idle";
  const rebuildingRepoId =
    rebuildFetcher.state !== "idle" ? String(rebuildFetcher.formData?.get("repo_id") || "") : "";

  const indexedReposCount = remoteIndex.repos.filter((r) => r.enabled && r.index_enabled).length;
  const totalSnapshotsCount = remoteIndex.repos.reduce(
    (acc, r) => acc + (r.snapshot?.snapshot_count ?? 0),
    0,
  );
  const effectiveModelDir = remoteIndex.embeddings.model_dir ?? remoteIndex.model_dir ?? null;

  const snippetRepo =
    remoteIndex.repos.find((r) => String(r.id) === selectedSnippetRepoId) ??
    remoteIndex.repos[0] ??
    null;
  const publicBaseUrl = resolvePublicIndexBaseUrl(remoteIndex.settings.public_url);
  const eidosYamlSnippet = buildEidosYamlSnippet(
    remoteIndex.settings.public_url,
    snippetRepo?.id ?? null,
  );
  const devPullSnippet = buildDeveloperPullSnippet();
  const githubWebhookUrl = `${publicBaseUrl}/webhooks/github`;
  const gitlabWebhookUrl = `${publicBaseUrl}/webhooks/gitlab`;

  return (
    <>
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="m-0 text-[21px] font-semibold tracking-[-0.02em] text-foreground">
            Remote Index &amp; Snapshots
          </h1>
          <p className="m-0 mt-1 text-[13px] text-ink-secondary">
            Centralized multi-repo Eidos snapshots, warm Harrier ONNX embeddings, push webhooks, and
            read-only developer sync.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <syncFetcher.Form method="post" action="/index">
            <input type="hidden" name="intent" value="sync_now" />
            <Button
              id="remote-index-sync-btn"
              type="submit"
              variant="outline"
              size="sm"
              disabled={!remoteIndex.index_service_configured || syncBusy}
              title={
                remoteIndex.index_service_configured
                  ? "Push PostgreSQL repo and remote index settings to index-service"
                  : "INDEX_SERVICE_URL is not configured on console-api"
              }
            >
              <RefreshCw
                data-icon="inline-start"
                className={syncBusy ? "animate-spin" : undefined}
              />
              {syncBusy ? "Syncing…" : "Sync Now"}
            </Button>
          </syncFetcher.Form>
          <Button
            id="remote-index-add-repo-btn"
            type="button"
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
          id="remote-index-feedback"
          variant={banner.kind}
          role={banner.kind === "danger" ? "alert" : "status"}
        >
          {banner.kind === "success" ? (
            <CheckCircle2 />
          ) : (
            <AlertTriangle />
          )}
          <AlertDescription>{banner.text}</AlertDescription>
        </Alert>
      )}

      {!remoteIndex.index_service_configured && (
        <Alert variant="warning" role="status" id="index-service-unconfigured-alert">
          <AlertTriangle />
          <AlertDescription>
            <strong>Index Service Not Configured:</strong> Set{" "}
            <code className="mono">INDEX_SERVICE_URL</code> on{" "}
            <code className="mono">console-api</code> to push configuration and trigger live
            snapshot rebuilds.
          </AlertDescription>
        </Alert>
      )}

      {remoteIndex.index_service_configured && !remoteIndex.index_service_reachable && (
        <Alert variant="danger" role="alert" id="index-service-unreachable-alert">
          <AlertTriangle />
          <AlertDescription>
            <strong>Index Service Unreachable:</strong>{" "}
            {remoteIndex.index_service_error || "Unable to reach DB-free index-service."}
          </AlertDescription>
        </Alert>
      )}

      {/* Top Status Strip */}
      <section
        className="grid grid-cols-[repeat(auto-fit,minmax(190px,1fr))] gap-3"
        aria-label="Remote index service status"
      >
        <Card>
          <CardContent className="flex min-w-0 flex-col gap-1.5 px-4 py-3.5">
            <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
              Deployment Mode
            </span>
            <div>
              <Badge
                variant={remoteIndex.deployment_mode === "index_only" ? "info" : "default"}
                data-testid="remote-index-mode-badge"
              >
                <Database />
                {remoteIndex.deployment_mode === "index_only"
                  ? "Remote Index Only"
                  : "Full Software Factory"}
              </Badge>
            </div>
            <span className="text-xs text-ink-secondary">
              {remoteIndex.deployment_mode === "index_only"
                ? "Zero Temporal · zero LLM keys"
                : "Shared with orchestration plane"}
            </span>
          </CardContent>
        </Card>

        <Card>
          <CardContent className="flex min-w-0 flex-col gap-1.5 px-4 py-3.5">
            <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
              Index Service
            </span>
            <div>
              <StatusBadge
                value={
                  remoteIndex.index_service_reachable
                    ? "reachable"
                    : remoteIndex.index_service_configured
                      ? "unreachable"
                      : "unconfigured"
                }
                tone={
                  remoteIndex.index_service_reachable
                    ? "success"
                    : remoteIndex.index_service_configured
                      ? "danger"
                      : "warning"
                }
                label={
                  remoteIndex.index_service_reachable
                    ? "reachable"
                    : remoteIndex.index_service_configured
                      ? "unreachable"
                      : "unconfigured"
                }
              />
            </div>
            <span className="truncate text-xs text-ink-secondary" title={remoteIndex.index_service_error ?? undefined}>
              {remoteIndex.index_service_reachable
                ? "DB-free snapshot & embed API"
                : remoteIndex.index_service_error || "Awaiting admin connection"}
            </span>
          </CardContent>
        </Card>

        <Card>
          <CardContent className="flex min-w-0 flex-col gap-1.5 px-4 py-3.5">
            <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
              Embeddings Worker
            </span>
            <div className="flex flex-wrap items-center gap-1.5">
              <StatusBadge
                value={
                  remoteIndex.embeddings.enabled
                    ? remoteIndex.embeddings.ready
                      ? "ready"
                      : "warming"
                    : "disabled"
                }
                tone={
                  remoteIndex.embeddings.enabled
                    ? remoteIndex.embeddings.ready
                      ? "success"
                      : "warning"
                    : "neutral"
                }
                label={
                  remoteIndex.embeddings.enabled
                    ? remoteIndex.embeddings.ready
                      ? "ready"
                      : "enabled (idle)"
                    : "disabled"
                }
              />
              {remoteIndex.embeddings.embedding_dim && (
                <Badge variant="neutral">{remoteIndex.embeddings.embedding_dim}d</Badge>
              )}
            </div>
            <span
              className="mono truncate text-xs text-ink-secondary"
              title={remoteIndex.embeddings.last_error ?? effectiveModelDir ?? undefined}
            >
              {remoteIndex.embeddings.last_error
                ? remoteIndex.embeddings.last_error
                : effectiveModelDir
                  ? `model_dir: ${effectiveModelDir}`
                  : "Harrier ONNX (/opt/eidos)"}
            </span>
          </CardContent>
        </Card>

        <Card>
          <CardContent className="flex min-w-0 flex-col gap-1 px-4 py-3.5">
            <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
              Indexed Repositories
            </span>
            <span className="mono text-2xl font-semibold leading-tight tracking-[-0.02em] text-foreground">
              {indexedReposCount} / {remoteIndex.repos.length}
            </span>
            <span className="text-xs text-ink-secondary">
              <span className="mono">{totalSnapshotsCount}</span> published snapshot
              {totalSnapshotsCount === 1 ? "" : "s"}
            </span>
          </CardContent>
        </Card>
      </section>

      {/* Multi-Repository Snapshot Table */}
      <Card>
        <CardHeader>
          <CardTitle id={reposHeadingId}>
            <Server />
            Indexed Repositories ({remoteIndex.repos.length})
          </CardTitle>
          <CardAction>
            <Badge variant="success">
              <Shield />
              Env-var refs only
            </Badge>
          </CardAction>
        </CardHeader>
        <TableContainer
          tabIndex={0}
          role="region"
          aria-labelledby={reposHeadingId}
        >
          {remoteIndex.repos.length === 0 ? (
            <Empty>
              <EmptyDescription>
                No repositories registered yet. Add a repository to start building read-only Eidos
                index snapshots.
              </EmptyDescription>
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
                {remoteIndex.repos.map((repo) => {
                  const snap = repo.snapshot;
                  const isRebuildingThis =
                    rebuildingRepoId === String(repo.id) || Boolean(snap?.rebuilding);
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
                        </div>
                      </TableCell>
                      <TableCell>
                        <div className="flex flex-col gap-1">
                          <Badge
                            variant={repo.index_enabled ? "success" : "neutral"}
                            className="w-fit"
                          >
                            {repo.index_enabled ? "enabled" : "paused"}
                          </Badge>
                          <span className="mono text-[11px] text-muted-foreground">
                            depth {repo.index_history_depth ?? remoteIndex.settings.history_depth} ·
                            max {repo.index_max_snapshots ?? remoteIndex.settings.max_snapshots}
                          </span>
                        </div>
                      </TableCell>
                      <TableCell>
                        <div className="flex flex-col gap-0.5 font-mono text-[11.5px] text-ink-secondary">
                          <span>token: {repo.token_env ?? "—"}</span>
                          <span>webhook: {repo.webhook_secret_env ?? "—"}</span>
                        </div>
                      </TableCell>
                      <TableCell>
                        <div className="flex flex-col gap-1">
                          <div className="flex flex-wrap items-center gap-1.5">
                            {snap?.latest_sha ? (
                              <code
                                className="mono rounded-sm bg-secondary px-1.5 py-0.5 text-xs font-semibold text-foreground"
                                title={snap.latest_sha}
                              >
                                {shortHash(snap.latest_sha, 8)}
                              </code>
                            ) : (
                              <span className="mono text-xs text-muted-foreground">No snapshot</span>
                            )}
                            <Badge variant="neutral">
                              {snap?.snapshot_count ?? 0} snap
                              {(snap?.snapshot_count ?? 0) === 1 ? "" : "s"}
                            </Badge>
                            {snap?.has_embeddings && (
                              <Badge variant="info">
                                <Cpu />
                                embeddings
                              </Badge>
                            )}
                            {isRebuildingThis && (
                              <Badge variant="warning">
                                <Loader2 className="animate-spin" />
                                rebuilding
                              </Badge>
                            )}
                          </div>
                          {snap?.latest_built_at && (
                            <span className="mono text-[11px] text-muted-foreground">
                              Built {formatRelativeAge(snap.latest_built_at, serverNowMs)}
                              {snap.schema_version ? ` · schema ${snap.schema_version}` : ""}
                            </span>
                          )}
                          {snap?.embedding_warning && (
                            <span
                              className="inline-flex items-center gap-1 text-[11.5px] text-warning"
                              role="status"
                            >
                              <AlertTriangle className="size-3 shrink-0" aria-hidden="true" />
                              {snap.embedding_warning}
                            </span>
                          )}
                          {snap?.last_error && (
                            <span
                              className="inline-flex items-center gap-1 text-[11.5px] font-medium text-destructive"
                              role="alert"
                            >
                              <AlertTriangle className="size-3 shrink-0" aria-hidden="true" />
                              {snap.last_error}
                            </span>
                          )}
                        </div>
                      </TableCell>
                      <TableCell>
                        <div className="flex flex-wrap items-center gap-1.5">
                          <Button
                            id={`rebuild-repo-${repo.id}-btn`}
                            type="button"
                            variant="outline"
                            size="sm"
                            disabled={
                              !remoteIndex.index_service_configured ||
                              !repo.enabled ||
                              !repo.index_enabled ||
                              isRebuildingThis
                            }
                            onClick={() => {
                              const fd = new FormData();
                              fd.set("intent", "rebuild_repo");
                              fd.set("repo_id", String(repo.id));
                              rebuildFetcher.submit(fd, { method: "post", action: "/index" });
                            }}
                          >
                            <RefreshCw
                              data-icon="inline-start"
                              className={isRebuildingThis ? "animate-spin" : undefined}
                            />
                            {isRebuildingThis ? "Rebuilding…" : "Rebuild Now"}
                          </Button>
                          <Button
                            type="button"
                            variant="ghost"
                            size="icon-sm"
                            aria-label={`Edit repository ${repo.slug}`}
                            title={`Edit ${repo.slug}`}
                            onClick={() => setRepoDialog(repo)}
                          >
                            <Pencil />
                          </Button>
                          <ConfirmActionButton
                            triggerAriaLabel={`Delete repository ${repo.slug}`}
                            triggerTitle={`Delete ${repo.slug}`}
                            triggerIcon={<Trash2 />}
                            variant="ghost"
                            size="icon-sm"
                            dialogTitle={`Delete repository '${repo.slug}'?`}
                            dialogDescription="Removes this repository from PostgreSQL and syncs the updated repository list to index-service."
                            confirmLabel="Delete Repository"
                            onConfirm={() => {
                              const fd = new FormData();
                              fd.set("intent", "delete_repo");
                              fd.set("repo_id", String(repo.id));
                              deleteFetcher.submit(fd, { method: "post", action: "/index" });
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

      {/* Global Settings & Developer Snippets */}
      <div className="grid grid-cols-1 items-start gap-4 min-[1025px]:grid-cols-[minmax(0,1fr)_minmax(0,1.15fr)]">
        <Card>
          <CardHeader>
            <CardTitle id={settingsHeadingId}>
              <Settings />
              Global Remote Index Settings
            </CardTitle>
            <CardDescription>
              Saved in PostgreSQL 18 and pushed automatically to DB-free{" "}
              <code className="mono">index-service</code>.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <Form
              key={`${remoteIndex.deployment_mode}-${remoteIndex.settings.enable_embeddings}-${remoteIndex.settings.history_depth}-${remoteIndex.settings.max_snapshots}-${remoteIndex.settings.poll_interval_seconds}-${remoteIndex.settings.public_url ?? ""}`}
              method="post"
              aria-labelledby={settingsHeadingId}
              className="flex flex-col gap-4"
            >
              <input type="hidden" name="intent" value="update_settings" />
              <FieldGroup>
                <label className="inline-flex cursor-pointer items-start gap-2.5 rounded-sm border border-border bg-secondary px-3 py-2.5 text-xs font-medium text-foreground">
                  <input
                    id="ri-enable-embeddings"
                    type="checkbox"
                    name="enable_embeddings"
                    defaultChecked={remoteIndex.settings.enable_embeddings}
                    className="mt-0.5 accent-primary"
                  />
                  <span className="flex flex-col gap-0.5">
                    <span>Enable Harrier ONNX Embeddings</span>
                    <span className="font-normal text-muted-foreground">
                      Builds <code className="mono">spec_embeddings</code> in snapshots and serves{" "}
                      <code className="mono">POST /v1/embed</code> via the isolated{" "}
                      <code className="mono">/opt/eidos</code> worker.
                    </span>
                  </span>
                </label>

                <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                  <Field>
                    <FieldLabel htmlFor="ri-history-depth">History Depth</FieldLabel>
                    <Input
                      id="ri-history-depth"
                      name="history_depth"
                      type="number"
                      min={1}
                      max={100000}
                      className="font-mono text-xs"
                      defaultValue={remoteIndex.settings.history_depth}
                      required
                    />
                  </Field>
                  <Field>
                    <FieldLabel htmlFor="ri-max-snapshots">Max Snapshots</FieldLabel>
                    <Input
                      id="ri-max-snapshots"
                      name="max_snapshots"
                      type="number"
                      min={1}
                      max={100}
                      className="font-mono text-xs"
                      defaultValue={remoteIndex.settings.max_snapshots}
                      required
                    />
                  </Field>
                  <Field>
                    <FieldLabel htmlFor="ri-poll-interval">Poll Interval (s)</FieldLabel>
                    <Input
                      id="ri-poll-interval"
                      name="poll_interval_seconds"
                      type="number"
                      min={0}
                      max={86400}
                      className="font-mono text-xs"
                      defaultValue={remoteIndex.settings.poll_interval_seconds}
                      required
                    />
                    <FieldDescription>0 = off (webhooks only)</FieldDescription>
                  </Field>
                </div>

                <Field>
                  <FieldLabel htmlFor="ri-public-url">Public Index URL</FieldLabel>
                  <Input
                    id="ri-public-url"
                    name="public_url"
                    type="url"
                    className="font-mono text-xs"
                    autoCorrect="off"
                    autoCapitalize="none"
                    spellCheck={false}
                    defaultValue={remoteIndex.settings.public_url ?? ""}
                    placeholder={DEFAULT_PUBLIC_INDEX_URL}
                  />
                  <FieldDescription>
                    Used in developer <code className="mono">eidos/eidos.yaml</code> and webhook
                    snippets (no embedded credentials).
                  </FieldDescription>
                </Field>

                <Field>
                  <FieldLabel htmlFor="ri-deployment-mode">Deployment Mode</FieldLabel>
                  <NativeSelect
                    id="ri-deployment-mode"
                    name="deployment_mode"
                    defaultValue={remoteIndex.deployment_mode}
                  >
                    <option value="index_only">Remote Index Only (index_only)</option>
                    <option value="full">Full Software Factory (full)</option>
                  </NativeSelect>
                  <FieldDescription>
                    Controls console navigation and setup behavior. Switching to{" "}
                    <code className="mono">full</code> requires Temporal &amp; worker services.
                  </FieldDescription>
                </Field>
              </FieldGroup>

              <div className="flex justify-end">
                <Button id="save-remote-index-settings-btn" type="submit" size="sm" disabled={settingsBusy}>
                  {settingsBusy ? "Saving…" : "Save Index Settings"}
                </Button>
              </div>
            </Form>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle id="developer-snippets-heading">
              <Terminal />
              Developer Setup &amp; Webhook Snippets
            </CardTitle>
            <CardDescription>
              Read-only snapshots &amp; remote query embeddings using{" "}
              <code className="mono">INDEX_READ_TOKEN</code>.
            </CardDescription>
          </CardHeader>
          <CardContent className="flex flex-col gap-4">
            {remoteIndex.repos.length > 0 && (
              <Field>
                <FieldLabel htmlFor="snippet-repo-select">Target Repository</FieldLabel>
                <NativeSelect
                  id="snippet-repo-select"
                  value={selectedSnippetRepoId}
                  onChange={(e) => setSelectedSnippetRepoId(e.target.value)}
                >
                  {remoteIndex.repos.map((r) => (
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

            <div className="flex flex-col gap-1.5">
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-semibold text-foreground">
                  2. Export read-only token &amp; pull snapshot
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
                Distribute only the read-only <code className="mono">INDEX_READ_TOKEN</code> to
                developer machines — never <code className="mono">FACTORY_API_TOKEN</code>.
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
          </CardContent>
        </Card>
      </div>

      {repoDialog !== null && (
        <RepoEditorSheet
          repo={repoDialog === "new" ? null : repoDialog}
          allowedSecrets={allowedSecrets}
          onSuccess={(message) => setBanner({ kind: "success", text: message })}
          onClose={() => setRepoDialog(null)}
        />
      )}
    </>
  );
}
