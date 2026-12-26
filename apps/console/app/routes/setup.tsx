import { CheckCircle2, Database, Layers, Shield } from "lucide-react";
import { useState } from "react";
import { Form, redirect, useActionData, useNavigation } from "react-router";

import type { Route } from "./+types/setup";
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
import { Field, FieldDescription, FieldGroup, FieldLabel } from "~/components/ui/field";
import { Input } from "~/components/ui/input";
import { NativeSelect } from "~/components/ui/native-select";
import { ConsoleApiError, createConsoleApiClient } from "~/lib/api.server";
import { requireOperatorSession } from "~/lib/session.server";
import type { DeploymentMode } from "~/lib/types";
import { cn } from "~/lib/utils";
import { parseIntStrict } from "~/lib/validation";

export const meta: Route.MetaFunction = () => [
  { title: "First-Boot Setup — Eidos Factory Console" },
  {
    name: "description",
    content: "Choose deployment mode (Remote Index Only or Full Software Factory) and configure initial repository settings.",
  },
];

export async function loader({ request }: Route.LoaderArgs) {
  const session = await requireOperatorSession(request);
  const client = createConsoleApiClient({ actor: session.actor });
  const status = await client.getSetupStatus();
  if (status.setup_completed) {
    throw redirect(status.deployment_mode === "index_only" ? "/index" : "/");
  }
  let allowedSecrets: {
    restricted: boolean;
    allowed_env_names: string[];
    max_concurrency_ceiling: number | null;
  } = {
    restricted: status.allowed_secret_envs_restricted,
    allowed_env_names: [],
    max_concurrency_ceiling: status.max_concurrency_ceiling,
  };
  try {
    allowedSecrets = await client.getAllowedSecrets();
  } catch {
    // non-fatal display metadata
  }
  return { actor: session.actor, status, allowedSecrets };
}

export async function action({ request }: Route.ActionArgs) {
  const session = await requireOperatorSession(request);
  const formData = await request.formData();

  const rawMode = String(formData.get("deployment_mode") || "full").trim();
  if (rawMode !== "full" && rawMode !== "index_only") {
    return Response.json(
      { error: "Deployment mode must be 'full' or 'index_only'." },
      { status: 400 },
    );
  }
  const deploymentMode: DeploymentMode = rawMode;

  const factoryName = String(formData.get("factory_name") || "").trim();
  const repoSlug = String(formData.get("repo_slug") || "").trim();
  const forge = String(formData.get("forge") || "github") as "github" | "gitlab" | "bare_git";
  const defaultBranch = String(formData.get("default_branch") || "main").trim() || "main";
  const cloneUrl = String(formData.get("clone_url") || "").trim() || null;
  const tokenEnv = String(formData.get("token_env") || "").trim() || null;
  const webhookSecretEnv = String(formData.get("webhook_secret_env") || "").trim() || null;
  const indexEnabled =
    formData.get("index_enabled_present") === "1"
      ? formData.get("index_enabled") === "on" || formData.get("index_enabled") === "true"
      : formData.has("index_enabled")
        ? formData.get("index_enabled") === "on" || formData.get("index_enabled") === "true"
        : true;

  if (!repoSlug.includes("/")) {
    return Response.json({ error: "Repository slug must use 'owner/name' format." }, { status: 400 });
  }

  const client = createConsoleApiClient({ actor: session.actor });

  if (deploymentMode === "index_only") {
    const enableEmbeddings =
      formData.get("enable_embeddings") === "on" || formData.get("enable_embeddings") === "true";
    const publicUrl = String(formData.get("public_url") || "").trim() || null;
    const pollInterval = parseIntStrict(formData.get("poll_interval_seconds"), {
      min: 0,
      max: 86_400,
      defaultValue: 0,
    });
    const historyDepth = parseIntStrict(formData.get("history_depth"), {
      min: 1,
      max: 100_000,
      defaultValue: 500,
    });
    const maxSnapshots = parseIntStrict(formData.get("max_snapshots"), {
      min: 1,
      max: 100,
      defaultValue: 5,
    });
    if (pollInterval === null || historyDepth === null || maxSnapshots === null) {
      return Response.json(
        { error: "History depth, max snapshots, and poll interval must be valid integers." },
        { status: 400 },
      );
    }

    try {
      await client.completeSetup({
        factory_name: factoryName || undefined,
        deployment_mode: "index_only",
        repository: {
          slug: repoSlug,
          forge,
          default_branch: defaultBranch,
          clone_url: cloneUrl,
          token_env: tokenEnv,
          webhook_secret_env: webhookSecretEnv,
          index_enabled: indexEnabled,
        },
        remote_index_config: {
          enable_embeddings: enableEmbeddings,
          history_depth: historyDepth,
          max_snapshots: maxSnapshots,
          poll_interval_seconds: pollInterval,
          public_url: publicUrl,
        },
      });
      return redirect("/index");
    } catch (err) {
      const message = err instanceof ConsoleApiError ? err.message : "Setup failed.";
      return Response.json(
        { error: message },
        { status: err instanceof ConsoleApiError ? err.status : 500 },
      );
    }
  }

  const providerName = String(formData.get("provider_name") || "").trim();
  const apiKeyEnv = String(formData.get("api_key_env") || "").trim();
  const maxRuns = parseIntStrict(formData.get("max_concurrent_runs"), {
    min: 1,
    max: 5000,
    defaultValue: 20,
  });
  const backoff = parseIntStrict(formData.get("backoff_max_retries"), {
    min: 0,
    max: 20,
    defaultValue: 5,
  });
  const defaultModel = String(formData.get("model") || "").trim();

  if (!providerName || !apiKeyEnv) {
    return Response.json(
      { error: "Provider name and API key environment variable name are required." },
      { status: 400 },
    );
  }
  if (!defaultModel) {
    return Response.json(
      { error: "Provide a default model identifier so starter agents are ready." },
      { status: 400 },
    );
  }
  if (maxRuns === null || backoff === null) {
    return Response.json(
      { error: "Concurrency cap and backoff retries must be valid integers." },
      { status: 400 },
    );
  }

  try {
    await client.completeSetup({
      factory_name: factoryName || undefined,
      deployment_mode: "full",
      model: defaultModel,
      repository: {
        slug: repoSlug,
        forge,
        default_branch: defaultBranch,
        clone_url: cloneUrl,
        token_env: tokenEnv,
        webhook_secret_env: webhookSecretEnv,
        index_enabled: indexEnabled,
      },
      provider: {
        name: providerName,
        api_key_env: apiKeyEnv,
        max_concurrent_runs: maxRuns,
        backoff_max_retries: backoff,
      },
    });
    return redirect("/agents?tab=agents");
  } catch (err) {
    const message = err instanceof ConsoleApiError ? err.message : "Setup failed.";
    return Response.json(
      { error: message },
      { status: err instanceof ConsoleApiError ? err.status : 500 },
    );
  }
}

export default function SetupWizardPage({ loaderData }: Route.ComponentProps) {
  const { allowedSecrets, status } = loaderData;
  const actionData = useActionData<{ error?: string }>();
  const navigation = useNavigation();
  const initialMode: DeploymentMode = status.deployment_mode === "index_only" ? "index_only" : "full";
  const [deploymentMode, setDeploymentMode] = useState<DeploymentMode>(initialMode);
  const [step, setStep] = useState<1 | 2 | 3>(1);
  const [factoryName, setFactoryName] = useState("eidos-factory");
  const [repoSlug, setRepoSlug] = useState("");
  const [forge, setForge] = useState<"github" | "gitlab" | "bare_git">("github");
  const [defaultBranch, setDefaultBranch] = useState("main");
  const [cloneUrl, setCloneUrl] = useState("");
  const [tokenEnv, setTokenEnv] = useState("GITHUB_TOKEN");
  const [webhookSecretEnv, setWebhookSecretEnv] = useState("GITHUB_WEBHOOK_SECRET");
  const [indexEnabled, setIndexEnabled] = useState(true);
  const [enableEmbeddings, setEnableEmbeddings] = useState(false);
  const [publicUrl, setPublicUrl] = useState("");
  const [pollIntervalSeconds, setPollIntervalSeconds] = useState("0");
  const [historyDepth, setHistoryDepth] = useState("500");
  const [maxSnapshots, setMaxSnapshots] = useState("5");
  const [providerName, setProviderName] = useState("openai");
  const [apiKeyEnv, setApiKeyEnv] = useState("OPENAI_API_KEY");
  const [maxConcurrent, setMaxConcurrent] = useState("20");
  const [backoffRetries, setBackoffRetries] = useState("5");
  const [model, setModel] = useState("gpt-5");
  const [stepError, setStepError] = useState<string | null>(null);

  const isIndexOnly = deploymentMode === "index_only";
  const busy = navigation.state === "submitting";
  const maxCeiling = allowedSecrets.max_concurrency_ceiling ?? 5000;
  const displayError = stepError || actionData?.error || null;

  const validateStep = (target: 1 | 2): string | null => {
    if (target === 1) {
      if (!factoryName.trim()) return "Factory name is required.";
      if (!repoSlug.trim() || !repoSlug.includes("/")) {
        return "Repository slug must use 'owner/name' format.";
      }
      return null;
    }
    if (isIndexOnly) {
      const pollVal = parseIntStrict(pollIntervalSeconds, { min: 0, max: 86_400 });
      if (pollVal === null) {
        return "Poll interval must be an integer between 0 and 86400 seconds.";
      }
      const depthVal = parseIntStrict(historyDepth, { min: 1, max: 100_000 });
      if (depthVal === null) {
        return "History depth must be an integer between 1 and 100000.";
      }
      const snapVal = parseIntStrict(maxSnapshots, { min: 1, max: 100 });
      if (snapVal === null) {
        return "Max snapshots must be an integer between 1 and 100.";
      }
      return null;
    }
    if (!providerName.trim() || !apiKeyEnv.trim()) {
      return "Provider name and API key environment variable name are required.";
    }
    if (!model.trim()) {
      return "Provide a default model identifier so starter agents are ready.";
    }
    const maxVal = parseIntStrict(maxConcurrent, {
      min: 1,
      max: maxCeiling,
    });
    if (maxVal === null) {
      return `Max concurrent runs must be an integer between 1 and ${maxCeiling}.`;
    }
    const backoffVal = parseIntStrict(backoffRetries, { min: 0, max: 20 });
    if (backoffVal === null) {
      return "Backoff max retries must be an integer between 0 and 20.";
    }
    return null;
  };

  const handleStepSelect = (next: 1 | 2 | 3) => {
    if (next > step) {
      const err = validateStep(1) || (next === 3 ? validateStep(2) : null);
      if (err) {
        setStepError(err);
        return;
      }
    }
    setStepError(null);
    setStep(next);
  };

  const steps = isIndexOnly
    ? [
        { n: 1 as const, label: "1. Mode & Repository" },
        { n: 2 as const, label: "2. Index Options" },
        { n: 3 as const, label: "3. Review & Launch" },
      ]
    : [
        { n: 1 as const, label: "1. Repository" },
        { n: 2 as const, label: "2. Provider & Model" },
        { n: 3 as const, label: "3. Review & Launch" },
      ];

  return (
    <main className="grid min-h-screen place-items-center bg-background p-6">
      <div className="flex w-full max-w-[680px] flex-col gap-4">
        <div className="flex items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div
              className="grid size-8 place-items-center rounded-sm bg-primary font-mono text-[13px] font-bold text-primary-foreground"
              aria-hidden="true"
            >
              EF
            </div>
            <div>
              <h1 className="m-0 text-[20px] font-semibold tracking-[-0.02em] text-foreground">
                Factory Setup Wizard
              </h1>
              <p className="m-0 text-[12.5px] text-muted-foreground">
                Stored in PostgreSQL 18 — environment variable references only, zero raw secrets.
              </p>
            </div>
          </div>
          {isIndexOnly ? (
            <Badge variant="info">
              <Database />
              Remote Index Only
            </Badge>
          ) : (
            <Badge variant="success">
              <Shield />
              {allowedSecrets.max_concurrency_ceiling !== null
                ? `Ceiling ${allowedSecrets.max_concurrency_ceiling}`
                : "Ceiling 5000 (default)"}
            </Badge>
          )}
        </div>

        <ol aria-label="Setup steps" className="m-0 grid list-none grid-cols-3 gap-2 p-0">
          {steps.map((s) => (
            <li key={s.n}>
              <button
                type="button"
                onClick={() => handleStepSelect(s.n)}
                aria-current={step === s.n ? "step" : undefined}
                className={
                  step === s.n
                    ? "w-full rounded-sm border border-primary bg-primary-tint px-3 py-2 text-left text-xs font-semibold text-primary"
                    : "w-full rounded-sm border border-border bg-card px-3 py-2 text-left text-xs font-medium text-muted-foreground hover:text-foreground"
                }
              >
                {s.label}
              </button>
            </li>
          ))}
        </ol>

        {displayError && (
          <Alert variant="danger" role="alert">
            <AlertDescription>{displayError}</AlertDescription>
          </Alert>
        )}

        <Form method="post" noValidate>
          <input type="hidden" name="index_enabled_present" value="1" />
          <Card>
            <CardHeader>
              <CardTitle>
                {step === 1
                  ? "Deployment Mode & Primary Repository"
                  : step === 2
                    ? isIndexOnly
                      ? "Remote Index Options"
                      : "Initial Model Provider & Default Model"
                    : "Confirm Initial Configuration"}
              </CardTitle>
              <CardDescription>
                {step === 1
                  ? "Choose how this instance operates and register the first repository."
                  : step === 2
                    ? isIndexOnly
                      ? "Configure optional snapshot retention, Harrier embeddings, and polling (no LLM keys needed)."
                      : "Reference a provider API key env var already mounted into worker pods."
                    : isIndexOnly
                      ? "Completing setup syncs sanitized repo config to index-service and opens Remote Index."
                      : "Completing setup enables ticket dispatch and assigns starter agents."}
              </CardDescription>
            </CardHeader>
            <CardContent className="flex flex-col gap-4">
              {/* Keep all active-mode fields in DOM so final Form submission includes values across steps */}
              <div className={step === 1 ? "block" : "hidden"}>
                <FieldGroup>
                  <fieldset className="m-0 border-0 p-0">
                    <legend className="mb-2 text-xs font-medium text-foreground">
                      Deployment Mode
                    </legend>
                    <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                      <label
                        htmlFor="setup-mode-index-only"
                        className={cn(
                          "flex cursor-pointer items-start gap-2.5 rounded-sm border p-3 transition-colors",
                          isIndexOnly
                            ? "border-primary bg-primary-tint"
                            : "border-border bg-secondary hover:bg-accent",
                        )}
                      >
                        <input
                          id="setup-mode-index-only"
                          type="radio"
                          name="deployment_mode"
                          value="index_only"
                          checked={isIndexOnly}
                          onChange={() => {
                            setDeploymentMode("index_only");
                            setStepError(null);
                          }}
                          className="mt-0.5 accent-primary"
                        />
                        <span className="flex flex-col gap-0.5">
                          <span className="flex items-center gap-1.5 text-xs font-semibold text-foreground">
                            <Database className="size-3.5 text-primary" aria-hidden="true" />
                            Remote Index Only
                          </span>
                          <span className="text-[11.5px] leading-snug text-muted-foreground">
                            Multi-repo Eidos snapshots, warm embeddings, and webhooks. Zero
                            Temporal, workers, or LLM API keys.
                          </span>
                        </span>
                      </label>

                      <label
                        htmlFor="setup-mode-full"
                        className={cn(
                          "flex cursor-pointer items-start gap-2.5 rounded-sm border p-3 transition-colors",
                          !isIndexOnly
                            ? "border-primary bg-primary-tint"
                            : "border-border bg-secondary hover:bg-accent",
                        )}
                      >
                        <input
                          id="setup-mode-full"
                          type="radio"
                          name="deployment_mode"
                          value="full"
                          checked={!isIndexOnly}
                          onChange={() => {
                            setDeploymentMode("full");
                            setStepError(null);
                          }}
                          className="mt-0.5 accent-primary"
                        />
                        <span className="flex flex-col gap-0.5">
                          <span className="flex items-center gap-1.5 text-xs font-semibold text-foreground">
                            <Layers className="size-3.5 text-primary" aria-hidden="true" />
                            Full Software Factory
                          </span>
                          <span className="text-[11.5px] leading-snug text-muted-foreground">
                            Autonomous tickets, SpecDelta approvals, worker sandboxes, merge waves,
                            and optional remote index.
                          </span>
                        </span>
                      </label>
                    </div>
                  </fieldset>

                  <Field>
                    <FieldLabel htmlFor="setup-factory-name">Factory Name</FieldLabel>
                    <Input
                      id="setup-factory-name"
                      name="factory_name"
                      value={factoryName}
                      onChange={(e) => setFactoryName(e.target.value)}
                      aria-required="true"
                    />
                  </Field>
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                    <Field>
                      <FieldLabel htmlFor="setup-repo-slug">Repository Slug</FieldLabel>
                      <Input
                        id="setup-repo-slug"
                        name="repo_slug"
                        placeholder="owner/repo"
                        autoCorrect="off"
                        autoCapitalize="none"
                        spellCheck={false}
                        value={repoSlug}
                        onChange={(e) => setRepoSlug(e.target.value)}
                        aria-required="true"
                      />
                    </Field>
                    <Field>
                      <FieldLabel htmlFor="setup-forge">Git Forge</FieldLabel>
                      <NativeSelect
                        id="setup-forge"
                        name="forge"
                        value={forge}
                        onChange={(e) => {
                          const next = e.target.value as "github" | "gitlab" | "bare_git";
                          setForge(next);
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
                        }}
                      >
                        <option value="github">GitHub</option>
                        <option value="gitlab">GitLab</option>
                        <option value="bare_git">Bare Git</option>
                      </NativeSelect>
                    </Field>
                  </div>
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                    <Field>
                      <FieldLabel htmlFor="setup-default-branch">Default Branch</FieldLabel>
                      <Input
                        id="setup-default-branch"
                        name="default_branch"
                        className="font-mono text-xs"
                        autoCorrect="off"
                        autoCapitalize="none"
                        spellCheck={false}
                        value={defaultBranch}
                        onChange={(e) => setDefaultBranch(e.target.value)}
                      />
                    </Field>
                    <Field>
                      <FieldLabel htmlFor="setup-clone-url">Clone URL (HTTPS)</FieldLabel>
                      <Input
                        id="setup-clone-url"
                        name="clone_url"
                        className="font-mono text-xs"
                        autoCorrect="off"
                        autoCapitalize="none"
                        spellCheck={false}
                        placeholder="https://github.com/owner/repo.git"
                        value={cloneUrl}
                        onChange={(e) => setCloneUrl(e.target.value)}
                      />
                    </Field>
                  </div>
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                    <Field>
                      <FieldLabel htmlFor="setup-token-env">Forge Token Env Var Name</FieldLabel>
                      <Input
                        id="setup-token-env"
                        name="token_env"
                        className="font-mono text-xs"
                        autoCorrect="off"
                        autoCapitalize="none"
                        spellCheck={false}
                        value={tokenEnv}
                        onChange={(e) => setTokenEnv(e.target.value)}
                      />
                    </Field>
                    <Field>
                      <FieldLabel htmlFor="setup-webhook-env">Webhook Secret Env Var Name</FieldLabel>
                      <Input
                        id="setup-webhook-env"
                        name="webhook_secret_env"
                        className="font-mono text-xs"
                        autoCorrect="off"
                        autoCapitalize="none"
                        spellCheck={false}
                        value={webhookSecretEnv}
                        onChange={(e) => setWebhookSecretEnv(e.target.value)}
                      />
                    </Field>
                  </div>
                  <label className="inline-flex cursor-pointer items-center gap-2 text-xs font-medium text-foreground">
                    <input
                      id="setup-index-enabled"
                      type="checkbox"
                      name="index_enabled"
                      checked={indexEnabled}
                      onChange={(e) => setIndexEnabled(e.target.checked)}
                      className="accent-primary"
                    />
                    Build remote index snapshots for this repository
                  </label>
                </FieldGroup>
              </div>

              <div className={step === 2 ? "block" : "hidden"}>
                {isIndexOnly ? (
                  <FieldGroup>
                    <Field>
                      <FieldLabel htmlFor="setup-public-url">
                        Public Index URL (Optional)
                      </FieldLabel>
                      <Input
                        id="setup-public-url"
                        name="public_url"
                        type="url"
                        className="font-mono text-xs"
                        autoCorrect="off"
                        autoCapitalize="none"
                        spellCheck={false}
                        placeholder="https://index.example.com"
                        value={publicUrl}
                        onChange={(e) => setPublicUrl(e.target.value)}
                      />
                      <FieldDescription>
                        Used in copyable <code className="mono">eidos/eidos.yaml</code> and webhook
                        snippets (defaults to <code className="mono">http://localhost:8081</code>).
                      </FieldDescription>
                    </Field>
                    <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                      <Field>
                        <FieldLabel htmlFor="setup-poll-interval">
                          Poll Interval (seconds)
                        </FieldLabel>
                        <Input
                          id="setup-poll-interval"
                          name="poll_interval_seconds"
                          type="number"
                          className="font-mono text-xs"
                          min={0}
                          max={86400}
                          value={pollIntervalSeconds}
                          onChange={(e) => setPollIntervalSeconds(e.target.value)}
                        />
                        <FieldDescription>0 disables background polling.</FieldDescription>
                      </Field>
                      <Field>
                        <FieldLabel htmlFor="setup-history-depth">History Depth</FieldLabel>
                        <Input
                          id="setup-history-depth"
                          name="history_depth"
                          type="number"
                          className="font-mono text-xs"
                          min={1}
                          max={100000}
                          value={historyDepth}
                          onChange={(e) => setHistoryDepth(e.target.value)}
                        />
                      </Field>
                      <Field>
                        <FieldLabel htmlFor="setup-max-snapshots">Max Snapshots</FieldLabel>
                        <Input
                          id="setup-max-snapshots"
                          name="max_snapshots"
                          type="number"
                          className="font-mono text-xs"
                          min={1}
                          max={100}
                          value={maxSnapshots}
                          onChange={(e) => setMaxSnapshots(e.target.value)}
                        />
                      </Field>
                    </div>
                    <label className="inline-flex cursor-pointer items-center gap-2 text-xs font-medium text-foreground">
                      <input
                        id="setup-enable-embeddings"
                        type="checkbox"
                        name="enable_embeddings"
                        checked={enableEmbeddings}
                        onChange={(e) => setEnableEmbeddings(e.target.checked)}
                        className="accent-primary"
                      />
                      Enable Harrier ONNX embeddings during snapshot builds &amp;{" "}
                      <code className="mono">POST /v1/embed</code>
                    </label>
                  </FieldGroup>
                ) : (
                  <FieldGroup>
                    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                      <Field>
                        <FieldLabel htmlFor="setup-provider-name">Provider Name</FieldLabel>
                        <Input
                          id="setup-provider-name"
                          name="provider_name"
                          value={providerName}
                          onChange={(e) => setProviderName(e.target.value)}
                          aria-required="true"
                        />
                      </Field>
                      <Field>
                        <FieldLabel htmlFor="setup-api-key-env">API Key Env Var Name</FieldLabel>
                        <Input
                          id="setup-api-key-env"
                          name="api_key_env"
                          className="font-mono text-xs"
                          value={apiKeyEnv}
                          onChange={(e) => setApiKeyEnv(e.target.value)}
                          aria-required="true"
                        />
                        <FieldDescription>
                          {allowedSecrets.restricted
                            ? `Allowlist: ${allowedSecrets.allowed_env_names.join(", ") || "none"}`
                            : "Name only (never paste raw API keys)."}
                        </FieldDescription>
                      </Field>
                    </div>
                    <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                      <Field>
                        <FieldLabel htmlFor="setup-model">Default Model</FieldLabel>
                        <Input
                          id="setup-model"
                          name="model"
                          className="font-mono text-xs"
                          value={model}
                          onChange={(e) => setModel(e.target.value)}
                          aria-required="true"
                        />
                      </Field>
                      <Field>
                        <FieldLabel htmlFor="setup-max-runs">Max Concurrent Runs</FieldLabel>
                        <Input
                          id="setup-max-runs"
                          name="max_concurrent_runs"
                          type="number"
                          className="font-mono text-xs"
                          min={1}
                          max={maxCeiling}
                          value={maxConcurrent}
                          onChange={(e) => setMaxConcurrent(e.target.value)}
                        />
                      </Field>
                      <Field>
                        <FieldLabel htmlFor="setup-backoff">Backoff Max Retries</FieldLabel>
                        <Input
                          id="setup-backoff"
                          name="backoff_max_retries"
                          type="number"
                          className="font-mono text-xs"
                          min={0}
                          max={20}
                          value={backoffRetries}
                          onChange={(e) => setBackoffRetries(e.target.value)}
                        />
                      </Field>
                    </div>
                  </FieldGroup>
                )}
              </div>

              {step === 3 && (
                <div className="flex flex-col gap-2 rounded-sm border border-border bg-secondary p-3.5 text-[13px]">
                  <div>
                    <span className="text-muted-foreground">Deployment Mode:</span>{" "}
                    <span className="mono font-semibold">
                      {isIndexOnly ? "Remote Index Only (index_only)" : "Full Software Factory (full)"}
                    </span>
                  </div>
                  <div>
                    <span className="text-muted-foreground">Factory:</span>{" "}
                    <span className="mono font-semibold">{factoryName}</span>
                  </div>
                  <div>
                    <span className="text-muted-foreground">Repository:</span>{" "}
                    <span className="mono font-semibold">
                      {repoSlug || "(missing)"} ({forge}, {defaultBranch}, index=
                      {indexEnabled ? "enabled" : "paused"})
                    </span>
                  </div>
                  {isIndexOnly ? (
                    <>
                      <div>
                        <span className="text-muted-foreground">Remote Index:</span>{" "}
                        <span className="mono font-semibold">
                          embeddings={enableEmbeddings ? "on" : "off"}, depth={historyDepth}, max=
                          {maxSnapshots}, poll={pollIntervalSeconds}s
                        </span>
                      </div>
                      <div>
                        <span className="text-muted-foreground">Public URL:</span>{" "}
                        <span className="mono font-semibold">
                          {publicUrl.trim() || "http://localhost:8081 (default)"}
                        </span>
                      </div>
                    </>
                  ) : (
                    <>
                      <div>
                        <span className="text-muted-foreground">Provider:</span>{" "}
                        <span className="mono font-semibold">
                          {providerName} ({apiKeyEnv}, cap {maxConcurrent})
                        </span>
                      </div>
                      <div>
                        <span className="text-muted-foreground">Default Model:</span>{" "}
                        <span className="mono font-semibold">{model}</span>
                      </div>
                    </>
                  )}
                </div>
              )}

              <div className="flex items-center justify-between gap-2 pt-2">
                <Button
                  type="button"
                  variant="outline"
                  onClick={() => {
                    setStepError(null);
                    setStep((s) => (s === 1 ? 1 : ((s - 1) as 1 | 2)));
                  }}
                  disabled={step === 1}
                >
                  Back
                </Button>
                {step < 3 ? (
                  <Button
                    type="button"
                    onClick={() => handleStepSelect((step + 1) as 2 | 3)}
                  >
                    Continue
                  </Button>
                ) : (
                  <Button id="complete-setup-btn" type="submit" disabled={busy}>
                    <CheckCircle2 data-icon="inline-start" />
                    {busy ? "Completing Setup…" : "Complete Setup"}
                  </Button>
                )}
              </div>
            </CardContent>
          </Card>
        </Form>
      </div>
    </main>
  );
}
