import {
  AlertTriangle,
  Bot,
  CheckCircle2,
  Cpu,
  History,
  Layers,
  Plus,
  Route as RouteIcon,
  Settings,
  Shield,
  Trash2,
  Wrench,
} from "lucide-react";
import { useEffect, useState } from "react";
import {
  Form,
  Link,
  useActionData,
  useFetcher,
  useNavigation,
  useSearchParams,
} from "react-router";

import type { Route } from "./+types/agents";
import { AllocationSimulator } from "~/components/AllocationSimulator";
import { ConfirmActionButton } from "~/components/ConfirmActionButton";
import { RevisionHistorySheet } from "~/components/RevisionHistorySheet";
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
import { Textarea } from "~/components/ui/textarea";
import { ConsoleApiError, createConsoleApiClient } from "~/lib/api.server";
import { formatPercent } from "~/lib/format";
import { requireOperatorSession } from "~/lib/session.server";
import {
  STAGE_TO_AGENT_ROLE,
  type AgentProfileRecord,
  type AgentRole,
  type AllocationRuleRecord,
  type AllocationStage,
  type HarnessRecord,
  type ManagedRepoRecord,
  type McpRiskLevel,
  type McpServerRecord,
  type McpTransport,
  type ProviderRecord,
  type TicketMode,
} from "~/lib/types";
import { cn } from "~/lib/utils";
import { parseIntStrict } from "~/lib/validation";

type HubTab = "agents" | "mcps" | "providers" | "harnesses" | "allocations" | "settings";

const HUB_TABS: readonly { id: HubTab; label: string; icon: typeof Bot }[] = [
  { id: "agents", label: "Agents", icon: Bot },
  { id: "mcps", label: "Tools & MCPs", icon: Wrench },
  { id: "providers", label: "Providers & Concurrency", icon: Cpu },
  { id: "harnesses", label: "Harnesses", icon: Layers },
  { id: "allocations", label: "Allocation Rules", icon: RouteIcon },
  { id: "settings", label: "Settings & Repos", icon: Settings },
];

const AGENT_ROLES: readonly AgentRole[] = ["triage", "researcher", "planner", "builder", "reviewer"];
const ALLOC_STAGES: readonly AllocationStage[] = ["triage", "research", "plan", "build", "review"];
const ALL_BUILTIN_SUGGESTIONS: readonly string[] = [
  "read_file",
  "search",
  "list_dir",
  "write_file",
  "edit_file",
  "bash",
];
const ALL_TOOL_KINDS: readonly string[] = ["read", "search", "list", "edit", "delete", "move", "execute", "fetch"];

export const meta: Route.MetaFunction = () => [
  { title: "Agents, Tools & Runtime — Eidos Factory Console" },
  {
    name: "description",
    content: "Manage ACP agents, HTTP-only MCP tools, provider concurrency caps, harnesses, allocation rules, and PostgreSQL 18 settings.",
  },
];

function splitCsv(raw: FormDataEntryValue | null): string[] {
  return String(raw || "")
    .split(/[\r\n,]+/)
    .map((s) => s.trim())
    .filter(Boolean);
}

export async function loader({ request }: Route.LoaderArgs) {
  const session = await requireOperatorSession(request);
  const url = new URL(request.url);
  const rawTab = url.searchParams.get("tab") || "agents";
  const activeTab: HubTab = HUB_TABS.some((t) => t.id === rawTab) ? (rawTab as HubTab) : "agents";
  const client = createConsoleApiClient({ actor: session.actor });

  const [
    agentsRes,
    mcpsRes,
    providersRes,
    harnessesRes,
    allocationsRes,
    reposRes,
    settings,
    allowedSecrets,
    utilization,
  ] = await Promise.all([
    client.listAgents(),
    client.listMcps(),
    client.listProviders(),
    client.listHarnesses(),
    client.listAllocations(),
    client.listRepos(),
    client.getSettings(),
    client.getAllowedSecrets(),
    client.getAgentsUtilization(),
  ]);

  return {
    activeTab,
    agents: agentsRes.items,
    mcps: mcpsRes.items,
    providers: providersRes.items,
    harnesses: harnessesRes.items,
    allocations: allocationsRes.items,
    repos: reposRes.items,
    settings,
    allowedSecrets,
    utilization,
  };
}

export async function action({ request }: Route.ActionArgs) {
  const session = await requireOperatorSession(request);
  const formData = await request.formData();
  const intent = String(formData.get("intent") || "");
  const client = createConsoleApiClient({ actor: session.actor });

  try {
    if (intent === "save_agent") {
      const idRaw = String(formData.get("agent_id") || "").trim();
      const isEdit = Boolean(idRaw);
      const maxRuns = parseIntStrict(formData.get("max_concurrent_runs"), { min: 1, max: 5000 });
      if (maxRuns === null) {
        return Response.json({ error: "max_concurrent_runs must be a positive integer." }, { status: 400 });
      }
      const mcpBindingsRaw = String(formData.get("mcp_bindings_json") || "[]");
      let parsedMcps: Array<{ mcp_server_id: number; allowed_tools: string[] }> = [];
      try {
        const tmp = JSON.parse(mcpBindingsRaw) as unknown;
        if (Array.isArray(tmp)) {
          parsedMcps = tmp as Array<{ mcp_server_id: number; allowed_tools: string[] }>;
        }
      } catch {
        return Response.json({ error: "Invalid MCP bindings payload." }, { status: 400 });
      }
      const body: Record<string, unknown> = {
        display_name: String(formData.get("display_name") || "").trim(),
        role: String(formData.get("role") || "builder"),
        harness_name: String(formData.get("harness_name") || "goose"),
        provider_name: String(formData.get("provider_name") || "").trim() || null,
        model: String(formData.get("model") || "").trim() || null,
        max_concurrent_runs: maxRuns,
        prompt_body: String(formData.get("prompt_body") || ""),
        allowed_builtins: splitCsv(formData.get("allowed_builtins")),
        allowed_tool_kinds: formData.getAll("allowed_tool_kinds").map((v) => String(v)),
        mcps: parsedMcps,
        enabled: formData.get("enabled") === "on",
        change_summary: String(formData.get("change_summary") || "").trim() || (isEdit ? "Updated agent" : "Created agent"),
      };
      if (isEdit) {
        const aid = parseIntStrict(idRaw, { min: 1 });
        if (aid === null) return Response.json({ error: "Invalid agent_id." }, { status: 400 });
        await client.updateAgent(aid, body);
        return { ok: true, message: `Updated agent #${aid}.` };
      }
      body.slug = String(formData.get("slug") || "").trim().toLowerCase();
      await client.createAgent(body);
      return { ok: true, message: `Created agent '${body.slug}'.` };
    }

    if (intent === "delete_agent") {
      const aid = parseIntStrict(formData.get("agent_id"), { min: 1 });
      if (aid === null) return Response.json({ error: "Invalid agent_id." }, { status: 400 });
      await client.deleteAgent(aid);
      return { ok: true, message: `Deleted agent #${aid}.` };
    }

    if (intent === "rollback_agent") {
      const aid = parseIntStrict(formData.get("entity_id"), { min: 1 });
      const ver = parseIntStrict(formData.get("target_version"), { min: 1 });
      if (aid === null || ver === null) return Response.json({ error: "Invalid rollback params." }, { status: 400 });
      await client.rollbackAgent(aid, ver);
      return { ok: true, message: `Rolled back agent #${aid} to v${ver} (saved as new revision).` };
    }

    if (intent === "save_mcp") {
      const idRaw = String(formData.get("mcp_id") || "").trim();
      const isEdit = Boolean(idRaw);
      const transport = String(formData.get("transport") || "streamable_http") as McpTransport;
      const riskLevel = String(formData.get("risk_level") || "read_only") as McpRiskLevel;
      const declaredTools = splitCsv(formData.get("declared_tools"));
      const authHeader = String(formData.get("auth_header_name") || "").trim() || null;
      const authTokenEnv = String(formData.get("auth_token_env") || "").trim() || null;
      const payload = {
        slug: String(formData.get("slug") || "").trim().toLowerCase(),
        display_name: String(formData.get("display_name") || "").trim(),
        transport,
        url: String(formData.get("url") || "").trim(),
        allow_private_host: formData.get("allow_private_host") === "on",
        auth_header_name: authHeader,
        auth_token_env: authTokenEnv,
        risk_level: riskLevel,
        declared_tools: declaredTools,
        enabled: formData.get("enabled") === "on",
        change_summary: String(formData.get("change_summary") || "").trim() || (isEdit ? "Updated MCP server" : "Created MCP server"),
      };
      if (isEdit) {
        const mid = parseIntStrict(idRaw, { min: 1 });
        if (mid === null) return Response.json({ error: "Invalid mcp_id." }, { status: 400 });
        await client.updateMcp(mid, payload);
        return { ok: true, message: `Updated MCP server #${mid}.` };
      }
      await client.createMcp(payload);
      return { ok: true, message: `Created MCP server '${payload.slug}'.` };
    }

    if (intent === "delete_mcp") {
      const mid = parseIntStrict(formData.get("mcp_id"), { min: 1 });
      if (mid === null) return Response.json({ error: "Invalid mcp_id." }, { status: 400 });
      await client.deleteMcp(mid);
      return { ok: true, message: `Deleted MCP server #${mid}.` };
    }

    if (intent === "rollback_mcp") {
      const mid = parseIntStrict(formData.get("entity_id"), { min: 1 });
      const ver = parseIntStrict(formData.get("target_version"), { min: 1 });
      if (mid === null || ver === null) return Response.json({ error: "Invalid rollback params." }, { status: 400 });
      await client.rollbackMcp(mid, ver);
      return { ok: true, message: `Rolled back MCP server #${mid} to v${ver} (saved as new revision).` };
    }

    if (intent === "save_provider") {
      const isEdit = formData.get("is_edit") === "true";
      const name = String(formData.get("name") || "").trim();
      const apiKeyEnv = String(formData.get("api_key_env") || "").trim();
      const maxRuns = parseIntStrict(formData.get("max_concurrent_runs"), { min: 1, max: 5000 });
      const backoff = parseIntStrict(formData.get("backoff_max_retries"), { min: 0, max: 20 });
      if (!name || !apiKeyEnv || maxRuns === null || backoff === null) {
        return Response.json({ error: "Provider name, env var, cap, and backoff are required." }, { status: 400 });
      }
      const enabled = formData.get("enabled") === "on";
      if (isEdit) {
        await client.updateProvider(name, { api_key_env: apiKeyEnv, max_concurrent_runs: maxRuns, backoff_max_retries: backoff, enabled });
        return { ok: true, message: `Updated provider '${name}'.` };
      }
      await client.createProvider({ name, api_key_env: apiKeyEnv, max_concurrent_runs: maxRuns, backoff_max_retries: backoff, enabled });
      return { ok: true, message: `Created provider '${name}'.` };
    }

    if (intent === "delete_provider") {
      const name = String(formData.get("name") || "").trim();
      if (!name) return Response.json({ error: "Provider name required." }, { status: 400 });
      await client.deleteProvider(name);
      return { ok: true, message: `Deleted provider '${name}'.` };
    }

    if (intent === "update_harness") {
      const name = String(formData.get("name") || "").trim();
      const image = String(formData.get("image") || "").trim();
      const timeout = parseIntStrict(formData.get("default_timeout_seconds"), { min: 30, max: 14_400 });
      const maxTurns = parseIntStrict(formData.get("max_turns_per_stage"), { min: 1, max: 500 });
      if (!name || timeout === null || maxTurns === null) {
        return Response.json({ error: "Invalid harness settings." }, { status: 400 });
      }
      await client.updateHarness(name, {
        image,
        default_timeout_seconds: timeout,
        max_turns_per_stage: maxTurns,
        enabled: formData.get("enabled") === "on",
      });
      return { ok: true, message: `Updated harness '${name}'.` };
    }

    if (intent === "create_allocation") {
      const stage = String(formData.get("stage") || "build") as AllocationStage;
      const agentId = parseIntStrict(formData.get("agent_profile_id"), { min: 1 });
      const priority = parseIntStrict(formData.get("priority"), { min: -1_000_000, max: 1_000_000, defaultValue: 100 });
      const rawRepo = String(formData.get("repo_id") || "").trim();
      const repoId = rawRepo ? parseIntStrict(rawRepo, { min: 1 }) : null;
      const rawMode = String(formData.get("mode") || "").trim();
      const mode = rawMode ? (rawMode as TicketMode) : null;
      if (agentId === null || priority === null || (rawRepo && repoId === null)) {
        return Response.json({ error: "Invalid allocation rule fields." }, { status: 400 });
      }
      await client.createAllocation({
        stage,
        repo_id: repoId,
        mode,
        domain_tag: String(formData.get("domain_tag") || "").trim() || null,
        label_tag: String(formData.get("label_tag") || "").trim() || null,
        priority,
        agent_profile_id: agentId,
        enabled: formData.get("enabled") === "on",
      });
      return { ok: true, message: `Created allocation rule for '${stage}'.` };
    }

    if (intent === "update_allocation") {
      const rid = parseIntStrict(formData.get("rule_id"), { min: 1 });
      const stage = String(formData.get("stage") || "build") as AllocationStage;
      const agentId = parseIntStrict(formData.get("agent_profile_id"), { min: 1 });
      const priority = parseIntStrict(formData.get("priority"), { min: -1_000_000, max: 1_000_000 });
      const rawRepo = String(formData.get("repo_id") || "").trim();
      const repoId = rawRepo ? parseIntStrict(rawRepo, { min: 1 }) : null;
      const rawMode = String(formData.get("mode") || "").trim();
      const mode = rawMode ? (rawMode as TicketMode) : null;
      if (rid === null || agentId === null || priority === null || (rawRepo && repoId === null)) {
        return Response.json({ error: "Invalid allocation rule fields." }, { status: 400 });
      }
      await client.updateAllocation(rid, {
        stage,
        repo_id: repoId,
        mode,
        domain_tag: String(formData.get("domain_tag") || "").trim() || null,
        label_tag: String(formData.get("label_tag") || "").trim() || null,
        priority,
        agent_profile_id: agentId,
        enabled: formData.get("enabled") === "on",
      });
      return { ok: true, message: `Updated allocation rule #${rid}.` };
    }

    if (intent === "delete_allocation") {
      const rid = parseIntStrict(formData.get("rule_id"), { min: 1 });
      if (rid === null) return Response.json({ error: "Invalid rule_id." }, { status: 400 });
      await client.deleteAllocation(rid);
      return { ok: true, message: `Deleted allocation rule #${rid}.` };
    }

    if (intent === "update_settings") {
      await client.updateSettings({
        factory_name: String(formData.get("factory_name") || "").trim(),
        base_ref: String(formData.get("base_ref") || "").trim(),
        strict_drift: formData.get("strict_drift") === "on",
        fail_on_warnings: formData.get("fail_on_warnings") === "on",
        protected_paths: splitCsv(formData.get("protected_paths")),
        allowed_egress_hosts: splitCsv(formData.get("allowed_egress_hosts")),
        temporal_address: String(formData.get("temporal_address") || "").trim(),
        temporal_namespace: String(formData.get("temporal_namespace") || "").trim(),
        temporal_task_queue: String(formData.get("temporal_task_queue") || "").trim(),
      });
      return { ok: true, message: "Updated PostgreSQL factory settings." };
    }

    if (intent === "save_repo") {
      const idRaw = String(formData.get("repo_id") || "").trim();
      const body: Record<string, unknown> = {
        slug: String(formData.get("slug") || "").trim(),
        forge: String(formData.get("forge") || "github"),
        default_branch: String(formData.get("default_branch") || "main").trim() || "main",
        clone_url: String(formData.get("clone_url") || "").trim() || null,
        token_env: String(formData.get("token_env") || "").trim() || null,
        webhook_secret_env: String(formData.get("webhook_secret_env") || "").trim() || null,
        api_base_url: String(formData.get("api_base_url") || "").trim() || null,
        enabled: formData.get("enabled") === "on",
      };
      if (idRaw) {
        const rid = parseIntStrict(idRaw, { min: 1 });
        if (rid === null) return Response.json({ error: "Invalid repo_id." }, { status: 400 });
        await client.updateRepo(rid, body);
        return { ok: true, message: `Updated repository #${rid}.` };
      }
      await client.createRepo(body);
      return { ok: true, message: `Registered repository '${body.slug}'.` };
    }

    if (intent === "delete_repo") {
      const rid = parseIntStrict(formData.get("repo_id"), { min: 1 });
      if (rid === null) return Response.json({ error: "Invalid repo_id." }, { status: 400 });
      await client.deleteRepo(rid);
      return { ok: true, message: `Deleted repository #${rid}.` };
    }

    return Response.json({ error: `Unsupported intent: ${intent}` }, { status: 400 });
  } catch (err) {
    const message = err instanceof ConsoleApiError ? err.message : "Operation failed.";
    return Response.json(
      { error: message },
      { status: err instanceof ConsoleApiError ? err.status : 500 },
    );
  }
}

function UtilizationBar({ active, max }: { active: number; max: number }) {
  const pct = Math.min(100, Math.round((active / Math.max(1, max)) * 100));
  return (
    <div className="flex min-w-[110px] flex-col gap-1">
      <div className="flex justify-between font-mono text-[11px] tabular-nums">
        <span>
          {active} / {max}
        </span>
        <span className="text-muted-foreground">{formatPercent(active / Math.max(1, max), 0)}</span>
      </div>
      <div
        role="progressbar"
        aria-valuenow={active}
        aria-valuemin={0}
        aria-valuemax={max}
        className="h-1.5 w-full overflow-hidden rounded-full bg-secondary"
      >
        <div
          className={cn(
            "h-full transition-all",
            pct >= 90 ? "bg-destructive" : pct >= 70 ? "bg-warning" : "bg-primary",
          )}
          style={{ width: `${pct}%` }}
        />
      </div>
    </div>
  );
}

function AgentEditorSheet({
  agent,
  harnesses,
  providers,
  mcps,
  ceiling,
  onClose,
}: {
  agent: AgentProfileRecord | null;
  harnesses: HarnessRecord[];
  providers: ProviderRecord[];
  mcps: McpServerRecord[];
  ceiling: number;
  onClose: () => void;
}) {
  const fetcher = useFetcher<{ ok?: boolean; error?: string; message?: string }>();
  const [role, setRole] = useState<AgentRole>(agent?.role ?? "builder");
  const [selectedKinds, setSelectedKinds] = useState<Set<string>>(
    new Set(agent?.allowed_tool_kinds ?? (agent?.role === "reviewer" ? ["read", "search", "list"] : ["read", "search", "list", "edit", "execute"])),
  );
  const [mcpBindings, setMcpBindings] = useState<Record<number, Set<string>>>(() => {
    const map: Record<number, Set<string>> = {};
    for (const b of agent?.mcps ?? []) {
      map[b.mcp_server_id] = new Set(b.allowed_tools);
    }
    return map;
  });

  useEffect(() => {
    if (fetcher.state === "idle" && fetcher.data?.ok) {
      onClose();
    }
  }, [fetcher.state, fetcher.data, onClose]);

  const isReadOnlyRole = role === "triage" || role === "researcher" || role === "reviewer";
  const hasMutatingSelection =
    Array.from(selectedKinds).some((k) => ["edit", "delete", "move", "execute"].includes(k)) ||
    Object.keys(mcpBindings).some((idStr) => {
      const m = mcps.find((s) => s.id === Number(idStr));
      return m && (m.risk_level === "mutating" || m.risk_level === "external");
    });

  const bindingsJson = JSON.stringify(
    Object.entries(mcpBindings).map(([idStr, tools]) => ({
      mcp_server_id: Number(idStr),
      allowed_tools: Array.from(tools).sort(),
    })),
  );

  return (
    <Sheet open onOpenChange={(o) => !o && onClose()}>
      <SheetContent side="right" closeLabel="Close agent editor">
        <SheetHeader>
          <SheetTitle>{agent ? `Edit Agent: ${agent.slug}` : "Create Agent Profile"}</SheetTitle>
          <SheetDescription>
            Configure harness, provider, concurrency cap, system prompt, built-in tools, and HTTP
            MCP tool allowlists (saves a new immutable revision).
          </SheetDescription>
        </SheetHeader>
        <SheetBody>
          {fetcher.data?.error && (
            <Alert variant="danger" role="alert">
              <AlertDescription>{fetcher.data.error}</AlertDescription>
            </Alert>
          )}
          {isReadOnlyRole && hasMutatingSelection && (
            <Alert variant="warning" role="status">
              <AlertTriangle />
              <AlertDescription>
                Read-only role <strong>{role}</strong> has mutating tool kinds or MCPs selected.
                Runtime ACP enforcement will still deny mutating calls in read-only stages.
              </AlertDescription>
            </Alert>
          )}
          <fetcher.Form method="post" action="/agents" className="flex flex-col gap-3.5">
            <input type="hidden" name="intent" value="save_agent" />
            {agent && <input type="hidden" name="agent_id" value={agent.id} />}
            <input type="hidden" name="mcp_bindings_json" value={bindingsJson} />

            <FieldGroup>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                {!agent && (
                  <Field>
                    <FieldLabel htmlFor="ag-slug">Slug</FieldLabel>
                    <Input id="ag-slug" name="slug" placeholder="sec-reviewer" required />
                  </Field>
                )}
                <Field>
                  <FieldLabel htmlFor="ag-name">Display Name</FieldLabel>
                  <Input
                    id="ag-name"
                    name="display_name"
                    defaultValue={agent?.display_name ?? ""}
                    required
                  />
                </Field>
              </div>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                <Field>
                  <FieldLabel htmlFor="ag-role">Role</FieldLabel>
                  <NativeSelect
                    id="ag-role"
                    name="role"
                    value={role}
                    onChange={(e) => setRole(e.target.value as AgentRole)}
                  >
                    {AGENT_ROLES.map((r) => (
                      <option key={r} value={r}>
                        {r}
                      </option>
                    ))}
                  </NativeSelect>
                </Field>
                <Field>
                  <FieldLabel htmlFor="ag-harness">ACP Harness</FieldLabel>
                  <NativeSelect
                    id="ag-harness"
                    name="harness_name"
                    defaultValue={agent?.harness_name ?? "goose"}
                  >
                    {harnesses.map((h) => (
                      <option key={h.name} value={h.name}>
                        {h.name}
                      </option>
                    ))}
                  </NativeSelect>
                </Field>
                <Field>
                  <FieldLabel htmlFor="ag-cap">Max Concurrent Runs</FieldLabel>
                  <Input
                    id="ag-cap"
                    name="max_concurrent_runs"
                    type="number"
                    min={1}
                    max={ceiling}
                    defaultValue={agent?.max_concurrent_runs ?? 4}
                    required
                  />
                </Field>
              </div>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <Field>
                  <FieldLabel htmlFor="ag-provider">Provider</FieldLabel>
                  <NativeSelect
                    id="ag-provider"
                    name="provider_name"
                    defaultValue={agent?.provider_name ?? ""}
                  >
                    <option value="">Unset (optional skip for triage)</option>
                    {providers.map((p) => (
                      <option key={p.name} value={p.name}>
                        {p.name}
                      </option>
                    ))}
                  </NativeSelect>
                </Field>
                <Field>
                  <FieldLabel htmlFor="ag-model">Model</FieldLabel>
                  <Input
                    id="ag-model"
                    name="model"
                    className="font-mono text-xs"
                    defaultValue={agent?.model ?? ""}
                    placeholder="gpt-5 / claude-sonnet-4-6"
                  />
                </Field>
              </div>
              <Field>
                <FieldLabel htmlFor="ag-prompt">System Prompt</FieldLabel>
                <Textarea
                  id="ag-prompt"
                  name="prompt_body"
                  className="min-h-[110px] font-mono text-xs"
                  defaultValue={agent?.prompt_body ?? ""}
                />
              </Field>
              <Field>
                <FieldLabel htmlFor="ag-builtins">Allowed Built-in Tools (comma-separated)</FieldLabel>
                <Input
                  id="ag-builtins"
                  name="allowed_builtins"
                  className="font-mono text-xs"
                  defaultValue={(agent?.allowed_builtins ?? ALL_BUILTIN_SUGGESTIONS.slice(0, 3)).join(", ")}
                />
                <FieldDescription>Deny-by-default: leave empty to block all built-ins.</FieldDescription>
              </Field>
              <Field>
                <FieldLabel>Allowed Tool Kinds</FieldLabel>
                <div className="flex flex-wrap gap-2">
                  {ALL_TOOL_KINDS.map((k) => {
                    const checked = selectedKinds.has(k);
                    return (
                      <label
                        key={k}
                        className="inline-flex cursor-pointer items-center gap-1.5 rounded-sm border border-border bg-secondary px-2 py-1 font-mono text-xs"
                      >
                        <input
                          type="checkbox"
                          name="allowed_tool_kinds"
                          value={k}
                          checked={checked}
                          onChange={() => {
                            const next = new Set(selectedKinds);
                            if (checked) next.delete(k);
                            else next.add(k);
                            setSelectedKinds(next);
                          }}
                        />
                        {k}
                      </label>
                    );
                  })}
                </div>
              </Field>

              <Field>
                <FieldLabel>Attached HTTP MCP Servers &amp; Tool Allowlists</FieldLabel>
                {mcps.length === 0 ? (
                  <FieldDescription>No MCP servers registered yet.</FieldDescription>
                ) : (
                  <div className="flex flex-col gap-2">
                    {mcps.map((m) => {
                      const attached = m.id in mcpBindings;
                      const toolsSet = mcpBindings[m.id] ?? new Set<string>();
                      return (
                        <div key={m.id} className="rounded-sm border border-border bg-secondary p-2.5">
                          <div className="flex items-center justify-between gap-2">
                            <label className="inline-flex cursor-pointer items-center gap-2 text-xs font-semibold">
                              <input
                                type="checkbox"
                                checked={attached}
                                onChange={() => {
                                  const next = { ...mcpBindings };
                                  if (attached) delete next[m.id];
                                  else next[m.id] = new Set<string>();
                                  setMcpBindings(next);
                                }}
                              />
                              <span className="mono">{m.slug}</span>
                              <span className="text-muted-foreground">({m.display_name})</span>
                            </label>
                            <Badge variant={m.risk_level === "read_only" ? "success" : "warning"}>
                              {m.risk_level}
                            </Badge>
                          </div>
                          {attached && m.declared_tools.length > 0 && (
                            <div className="mt-2 flex flex-wrap gap-1.5 pl-5">
                              {m.declared_tools.map((t) => {
                                const tChecked = toolsSet.has(t);
                                return (
                                  <label
                                    key={t}
                                    className="inline-flex cursor-pointer items-center gap-1 rounded-sm border border-border bg-card px-1.5 py-0.5 font-mono text-[11px]"
                                  >
                                    <input
                                      type="checkbox"
                                      checked={tChecked}
                                      onChange={() => {
                                        const next = { ...mcpBindings };
                                        const s = new Set(toolsSet);
                                        if (tChecked) s.delete(t);
                                        else s.add(t);
                                        next[m.id] = s;
                                        setMcpBindings(next);
                                      }}
                                    />
                                    {t}
                                  </label>
                                );
                              })}
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}
              </Field>

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <Field>
                  <FieldLabel htmlFor="ag-summary">Change Summary</FieldLabel>
                  <Input id="ag-summary" name="change_summary" placeholder="Reason for revision…" />
                </Field>
                <label className="mt-5 inline-flex cursor-pointer items-center gap-2 text-xs font-medium">
                  <input type="checkbox" name="enabled" defaultChecked={agent?.enabled ?? true} />
                  Enabled
                </label>
              </div>
            </FieldGroup>

            <div className="flex justify-end gap-2">
              <Button type="button" variant="outline" onClick={onClose}>
                Cancel
              </Button>
              <Button type="submit" disabled={fetcher.state !== "idle"}>
                {fetcher.state !== "idle" ? "Saving…" : agent ? "Save Revision" : "Create Agent"}
              </Button>
            </div>
          </fetcher.Form>
        </SheetBody>
      </SheetContent>
    </Sheet>
  );
}

function McpEditorSheet({
  mcp,
  allowedEnvs,
  onClose,
}: {
  mcp: McpServerRecord | null;
  allowedEnvs: { restricted: boolean; allowed_env_names: string[] };
  onClose: () => void;
}) {
  const fetcher = useFetcher<{ ok?: boolean; error?: string }>();
  useEffect(() => {
    if (fetcher.state === "idle" && fetcher.data?.ok) onClose();
  }, [fetcher.state, fetcher.data, onClose]);

  return (
    <Sheet open onOpenChange={(o) => !o && onClose()}>
      <SheetContent side="right" closeLabel="Close MCP editor">
        <SheetHeader>
          <SheetTitle>{mcp ? `Edit MCP Server: ${mcp.slug}` : "Register HTTP MCP Server"}</SheetTitle>
          <SheetDescription>
            Only streamable_http and sse transports are supported (stdio MCPs are forbidden). Use
            environment variable names for credentials, never raw values.
          </SheetDescription>
        </SheetHeader>
        <SheetBody>
          {fetcher.data?.error && (
            <Alert variant="danger" role="alert">
              <AlertDescription>{fetcher.data.error}</AlertDescription>
            </Alert>
          )}
          <fetcher.Form method="post" action="/agents" className="flex flex-col gap-3.5">
            <input type="hidden" name="intent" value="save_mcp" />
            {mcp && <input type="hidden" name="mcp_id" value={mcp.id} />}
            <FieldGroup>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                {!mcp && (
                  <Field>
                    <FieldLabel htmlFor="mcp-slug">Slug</FieldLabel>
                    <Input id="mcp-slug" name="slug" placeholder="docs-search" required />
                  </Field>
                )}
                <Field>
                  <FieldLabel htmlFor="mcp-name">Display Name</FieldLabel>
                  <Input
                    id="mcp-name"
                    name="display_name"
                    defaultValue={mcp?.display_name ?? ""}
                    required
                  />
                </Field>
              </div>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <Field>
                  <FieldLabel htmlFor="mcp-transport">Transport</FieldLabel>
                  <NativeSelect
                    id="mcp-transport"
                    name="transport"
                    defaultValue={mcp?.transport ?? "streamable_http"}
                  >
                    <option value="streamable_http">streamable_http</option>
                    <option value="sse">sse</option>
                  </NativeSelect>
                </Field>
                <Field>
                  <FieldLabel htmlFor="mcp-risk">Risk Level</FieldLabel>
                  <NativeSelect id="mcp-risk" name="risk_level" defaultValue={mcp?.risk_level ?? "read_only"}>
                    <option value="read_only">read_only</option>
                    <option value="mutating">mutating</option>
                    <option value="external">external</option>
                  </NativeSelect>
                </Field>
              </div>
              <Field>
                <FieldLabel htmlFor="mcp-url">Server URL (HTTPS or opt-in internal HTTP)</FieldLabel>
                <Input
                  id="mcp-url"
                  name="url"
                  className="font-mono text-xs"
                  defaultValue={mcp?.url ?? ""}
                  placeholder="https://mcp.example.com/v1/mcp"
                  required
                />
              </Field>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <Field>
                  <FieldLabel htmlFor="mcp-header">Auth Header Name</FieldLabel>
                  <Input
                    id="mcp-header"
                    name="auth_header_name"
                    className="font-mono text-xs"
                    defaultValue={mcp?.auth_header_name ?? ""}
                    placeholder="Authorization"
                  />
                </Field>
                <Field>
                  <FieldLabel htmlFor="mcp-env">Auth Token Env Var Name</FieldLabel>
                  <Input
                    id="mcp-env"
                    name="auth_token_env"
                    className="font-mono text-xs"
                    defaultValue={mcp?.auth_token_env ?? ""}
                    placeholder="DOCS_API_KEY"
                  />
                  {allowedEnvs.restricted && (
                    <FieldDescription>
                      Allowlist: {allowedEnvs.allowed_env_names.join(", ")}
                    </FieldDescription>
                  )}
                </Field>
              </div>
              <Field>
                <FieldLabel htmlFor="mcp-tools">Declared Tools (comma-separated)</FieldLabel>
                <Textarea
                  id="mcp-tools"
                  name="declared_tools"
                  className="min-h-[70px] font-mono text-xs"
                  defaultValue={(mcp?.declared_tools ?? []).join(", ")}
                  placeholder="search_docs, get_page"
                />
              </Field>
              <div className="flex flex-wrap gap-4">
                <label className="inline-flex cursor-pointer items-center gap-2 text-xs">
                  <input
                    type="checkbox"
                    name="allow_private_host"
                    defaultChecked={mcp?.allow_private_host ?? false}
                  />
                  Allow private/cluster-internal host
                </label>
                <label className="inline-flex cursor-pointer items-center gap-2 text-xs">
                  <input type="checkbox" name="enabled" defaultChecked={mcp?.enabled ?? true} />
                  Enabled
                </label>
              </div>
              <Field>
                <FieldLabel htmlFor="mcp-summary">Change Summary</FieldLabel>
                <Input id="mcp-summary" name="change_summary" placeholder="Reason for revision…" />
              </Field>
            </FieldGroup>
            <div className="flex justify-end gap-2">
              <Button type="button" variant="outline" onClick={onClose}>
                Cancel
              </Button>
              <Button type="submit" disabled={fetcher.state !== "idle"}>
                {fetcher.state !== "idle" ? "Saving…" : mcp ? "Save Revision" : "Register MCP"}
              </Button>
            </div>
          </fetcher.Form>
        </SheetBody>
      </SheetContent>
    </Sheet>
  );
}

export default function AgentsHubPage({ loaderData }: Route.ComponentProps) {
  const {
    activeTab,
    agents,
    mcps,
    providers,
    harnesses,
    allocations,
    repos,
    settings,
    allowedSecrets,
    utilization,
  } = loaderData;
  const actionData = useActionData<{ ok?: boolean; message?: string; error?: string }>();
  const navigation = useNavigation();
  const [, setSearchParams] = useSearchParams();
  const deleteFetcher = useFetcher<{ ok?: boolean; message?: string; error?: string }>();

  const [editingAgent, setEditingAgent] = useState<AgentProfileRecord | "new" | null>(null);
  const [editingMcp, setEditingMcp] = useState<McpServerRecord | "new" | null>(null);
  const [editingProvider, setEditingProvider] = useState<ProviderRecord | null>(null);
  const [editingRule, setEditingRule] = useState<AllocationRuleRecord | null>(null);
  const [editingRepo, setEditingRepo] = useState<ManagedRepoRecord | null>(null);
  const [allocStage, setAllocStage] = useState<AllocationStage>("build");
  const [banner, setBanner] = useState<{ kind: "success" | "danger"; message: string } | null>(null);
  const [historyTarget, setHistoryTarget] = useState<{
    kind: "agent" | "mcp";
    id: number;
  } | null>(null);

  useEffect(() => {
    if (!actionData) return;
    if (actionData.ok) {
      setEditingProvider(null);
      setEditingRule(null);
      setEditingRepo(null);
      setAllocStage("build");
      if (actionData.message) {
        setBanner({ kind: "success", message: actionData.message });
      }
    } else if (actionData.error) {
      setBanner({ kind: "danger", message: actionData.error });
    }
  }, [actionData]);

  useEffect(() => {
    if (deleteFetcher.state !== "idle" || !deleteFetcher.data) return;
    if (deleteFetcher.data.error) {
      setBanner({ kind: "danger", message: deleteFetcher.data.error });
    } else if (deleteFetcher.data.message) {
      setBanner({ kind: "success", message: deleteFetcher.data.message });
    }
  }, [deleteFetcher.state, deleteFetcher.data]);

  const busy = navigation.state === "submitting";
  const maxCeiling = allowedSecrets.max_concurrency_ceiling ?? 5000;
  const agentMap = new Map(agents.map((a) => [a.id, a]));
  const repoMap = new Map(repos.map((r) => [r.id, r]));
  const requiredAllocRole = STAGE_TO_AGENT_ROLE[allocStage];
  const matchingAllocAgents = agents.filter((a) => a.role === requiredAllocRole);
  const activeHistoryAgent =
    historyTarget?.kind === "agent" ? agents.find((a) => a.id === historyTarget.id) ?? null : null;
  const activeHistoryMcp =
    historyTarget?.kind === "mcp" ? mcps.find((m) => m.id === historyTarget.id) ?? null : null;

  return (
    <>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="m-0 text-[21px] font-semibold tracking-[-0.02em] text-foreground">
            Agents, Tools &amp; Runtime Configuration
          </h1>
          <p className="m-0 mt-1 text-[13px] text-ink-secondary">
            Live PostgreSQL 18 control plane for ACP harnesses, HTTP-only MCP allowlists, provider
            concurrency caps, and versioned agent allocations.
          </p>
        </div>
        <Badge variant="success">
          <Shield />
          {utilization.max_concurrency_ceiling !== null
            ? `Env names only · Ceiling ${utilization.max_concurrency_ceiling}`
            : "Env names only · Ceiling 5000 (default)"}
        </Badge>
      </div>

      {banner?.kind === "success" && (
        <Alert variant="success" role="status" id="agents-feedback">
          <CheckCircle2 />
          <AlertDescription>{banner.message}</AlertDescription>
        </Alert>
      )}
      {banner?.kind === "danger" && (
        <Alert variant="danger" role="alert" id="agents-error">
          <AlertDescription>{banner.message}</AlertDescription>
        </Alert>
      )}

      {/* Bookmarkable tab navigation */}
      <nav
        aria-label="Agents hub sections"
        className="flex flex-wrap gap-1 border-b border-border pb-2"
      >
        {HUB_TABS.map(({ id, label, icon: Icon }) => {
          const isActive = activeTab === id;
          return (
            <Link
              key={id}
              to={`/agents?tab=${id}`}
              onClick={(e) => {
                e.preventDefault();
                setSearchParams({ tab: id });
              }}
              aria-current={isActive ? "page" : undefined}
              className={cn(
                "inline-flex min-h-8 items-center gap-1.5 rounded-sm px-3 py-1.5 text-[13px] font-medium no-underline transition-colors",
                isActive
                  ? "bg-primary-tint font-semibold text-primary"
                  : "text-ink-secondary hover:bg-accent hover:text-foreground",
              )}
            >
              <Icon className="size-3.5" aria-hidden="true" />
              {label}
            </Link>
          );
        })}
      </nav>

      {/* TAB 1: AGENTS */}
      {activeTab === "agents" && (
        <Card>
          <CardHeader className="flex flex-row items-center justify-between gap-3">
            <div>
              <CardTitle>Versioned Agent Profiles ({agents.length})</CardTitle>
              <CardDescription>
                Each edit creates an immutable revision; running tickets snapshot their resolved
                profile version and MCP allowlist.
              </CardDescription>
            </div>
            <Button type="button" size="sm" onClick={() => setEditingAgent("new")}>
              <Plus data-icon="inline-start" />
              New Agent
            </Button>
          </CardHeader>
          <TableContainer>
            {agents.length === 0 ? (
              <Empty>
                <EmptyDescription>No agent profiles configured.</EmptyDescription>
              </Empty>
            ) : (
              <Table>
                <TableHeader>
                  <TableRow className="hover:bg-transparent">
                    <TableHead>Agent</TableHead>
                    <TableHead>Role</TableHead>
                    <TableHead>Harness / Provider / Model</TableHead>
                    <TableHead>MCPs</TableHead>
                    <TableHead>Utilization</TableHead>
                    <TableHead>Actions</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {agents.map((ag) => (
                    <TableRow key={ag.id}>
                      <TableCell>
                        <div className="flex items-center gap-1.5">
                          <span className="mono font-semibold">{ag.slug}</span>
                          <Badge variant="neutral">v{ag.version}</Badge>
                          {!ag.enabled && <Badge variant="danger">disabled</Badge>}
                          {ag.has_mutating_warning && (
                            <Badge variant="warning" title="Read-only role with mutating tool/MCP">
                              <AlertTriangle />
                              mutating
                            </Badge>
                          )}
                        </div>
                        <div className="text-xs text-muted-foreground">{ag.display_name}</div>
                      </TableCell>
                      <TableCell className="mono text-xs">{ag.role}</TableCell>
                      <TableCell className="mono text-xs">
                        {ag.harness_name} · {ag.provider_name ?? "unset"} / {ag.model ?? "unset"}
                      </TableCell>
                      <TableCell className="mono text-xs">{ag.mcps.length} bound</TableCell>
                      <TableCell>
                        <UtilizationBar active={ag.active_runs} max={ag.max_concurrent_runs} />
                      </TableCell>
                      <TableCell>
                        <div className="flex items-center gap-1.5">
                          <Button type="button" variant="outline" size="sm" onClick={() => setEditingAgent(ag)}>
                            Edit
                          </Button>
                          <Button
                            type="button"
                            variant="ghost"
                            size="sm"
                            onClick={() =>
                              setHistoryTarget({
                                kind: "agent",
                                id: ag.id,
                              })
                            }
                          >
                            <History data-icon="inline-start" />
                            History
                          </Button>
                          <ConfirmActionButton
                            triggerAriaLabel={`Delete agent ${ag.slug}`}
                            triggerIcon={<Trash2 />}
                            variant="ghost"
                            size="icon-sm"
                            dialogTitle={`Delete agent '${ag.slug}'?`}
                            dialogDescription="Fails safely (409) if allocation rules still reference this agent."
                            confirmLabel="Delete Agent"
                            onConfirm={() => {
                              const fd = new FormData();
                              fd.set("intent", "delete_agent");
                              fd.set("agent_id", String(ag.id));
                              deleteFetcher.submit(fd, { method: "post" });
                            }}
                          />
                        </div>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </TableContainer>
        </Card>
      )}

      {/* TAB 2: TOOLS & MCPS */}
      {activeTab === "mcps" && (
        <Card>
          <CardHeader className="flex flex-row items-center justify-between gap-3">
            <div>
              <CardTitle>HTTP-Only MCP Servers ({mcps.length})</CardTitle>
              <CardDescription>
                <code>streamable_http</code> and <code>sse</code> transports only —{" "}
                <code>stdio</code> servers are rejected.
              </CardDescription>
            </div>
            <Button type="button" size="sm" onClick={() => setEditingMcp("new")}>
              <Plus data-icon="inline-start" />
              New MCP Server
            </Button>
          </CardHeader>
          <TableContainer>
            {mcps.length === 0 ? (
              <Empty>
                <EmptyDescription>No HTTP MCP servers registered yet.</EmptyDescription>
              </Empty>
            ) : (
              <Table>
                <TableHeader>
                  <TableRow className="hover:bg-transparent">
                    <TableHead>Server</TableHead>
                    <TableHead>Transport / URL</TableHead>
                    <TableHead>Auth Env Ref</TableHead>
                    <TableHead>Risk</TableHead>
                    <TableHead>Tools</TableHead>
                    <TableHead>Actions</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {mcps.map((m) => (
                    <TableRow key={m.id}>
                      <TableCell>
                        <div className="flex items-center gap-1.5">
                          <span className="mono font-semibold">{m.slug}</span>
                          <Badge variant="neutral">v{m.version}</Badge>
                          {!m.enabled && <Badge variant="danger">disabled</Badge>}
                        </div>
                        <div className="text-xs text-muted-foreground">{m.display_name}</div>
                      </TableCell>
                      <TableCell className="mono max-w-[260px] truncate text-xs">
                        {m.transport} · {m.url}
                      </TableCell>
                      <TableCell className="mono text-xs">{m.auth_token_env ?? "none"}</TableCell>
                      <TableCell>
                        <Badge variant={m.risk_level === "read_only" ? "success" : "warning"}>
                          {m.risk_level}
                        </Badge>
                      </TableCell>
                      <TableCell className="mono text-xs">{m.declared_tools.length}</TableCell>
                      <TableCell>
                        <div className="flex items-center gap-1.5">
                          <Button type="button" variant="outline" size="sm" onClick={() => setEditingMcp(m)}>
                            Edit
                          </Button>
                          <Button
                            type="button"
                            variant="ghost"
                            size="sm"
                            onClick={() =>
                              setHistoryTarget({
                                kind: "mcp",
                                id: m.id,
                              })
                            }
                          >
                            <History data-icon="inline-start" />
                            History
                          </Button>
                          <ConfirmActionButton
                            triggerAriaLabel={`Delete MCP ${m.slug}`}
                            triggerIcon={<Trash2 />}
                            variant="ghost"
                            size="icon-sm"
                            dialogTitle={`Delete MCP server '${m.slug}'?`}
                            dialogDescription="Fails safely (409) if any agent profile binds this server."
                            confirmLabel="Delete MCP"
                            onConfirm={() => {
                              const fd = new FormData();
                              fd.set("intent", "delete_mcp");
                              fd.set("mcp_id", String(m.id));
                              deleteFetcher.submit(fd, { method: "post" });
                            }}
                          />
                        </div>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </TableContainer>
        </Card>
      )}

      {/* TAB 3: PROVIDERS & CONCURRENCY */}
      {activeTab === "providers" && (
        <div className="flex flex-col gap-4">
          <Card>
            <CardHeader>
              <CardTitle>Providers &amp; Live Lease Utilization</CardTitle>
              <CardDescription>
                Cross-replica concurrency caps enforced atomically via PostgreSQL runtime_leases.
              </CardDescription>
            </CardHeader>
            <TableContainer>
              <Table>
                <TableHeader>
                  <TableRow className="hover:bg-transparent">
                    <TableHead>Provider</TableHead>
                    <TableHead>API Key Env Ref</TableHead>
                    <TableHead>Backoff Retries</TableHead>
                    <TableHead>Utilization</TableHead>
                    <TableHead>Status</TableHead>
                    <TableHead>Actions</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {providers.map((p) => (
                    <TableRow key={p.name}>
                      <TableCell className="mono font-semibold">{p.name}</TableCell>
                      <TableCell className="mono text-xs">{p.api_key_env}</TableCell>
                      <TableCell className="mono text-xs">{p.backoff_max_retries}</TableCell>
                      <TableCell>
                        <UtilizationBar active={p.active_runs} max={p.max_concurrent_runs} />
                      </TableCell>
                      <TableCell>
                        <Badge variant={p.enabled ? "success" : "danger"}>
                          {p.enabled ? "enabled" : "disabled"}
                        </Badge>
                      </TableCell>
                      <TableCell>
                        <div className="flex items-center gap-1.5">
                          <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            onClick={() => setEditingProvider(p)}
                          >
                            Edit
                          </Button>
                          <ConfirmActionButton
                            triggerAriaLabel={`Delete provider ${p.name}`}
                            triggerIcon={<Trash2 />}
                            variant="ghost"
                            size="icon-sm"
                            dialogTitle={`Delete provider '${p.name}'?`}
                            dialogDescription="Fails safely if agent profiles still reference this provider."
                            confirmLabel="Delete Provider"
                            onConfirm={() => {
                              const fd = new FormData();
                              fd.set("intent", "delete_provider");
                              fd.set("name", p.name);
                              deleteFetcher.submit(fd, { method: "post" });
                            }}
                          />
                        </div>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </TableContainer>
          </Card>

          <Card>
            <CardHeader className="flex flex-row items-center justify-between gap-2">
              <CardTitle>
                {editingProvider ? `Edit Provider: ${editingProvider.name}` : "Add Provider"}
              </CardTitle>
              {editingProvider && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => setEditingProvider(null)}
                >
                  Cancel Edit
                </Button>
              )}
            </CardHeader>
            <CardContent>
              <Form key={editingProvider?.name ?? "new"} method="post" className="flex flex-col gap-3">
                <input type="hidden" name="intent" value="save_provider" />
                <input type="hidden" name="is_edit" value={editingProvider ? "true" : "false"} />
                {editingProvider && <input type="hidden" name="name" value={editingProvider.name} />}
                <FieldGroup>
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-4">
                    <Field>
                      <FieldLabel htmlFor="prov-name">Name</FieldLabel>
                      <Input
                        id="prov-name"
                        name={editingProvider ? undefined : "name"}
                        defaultValue={editingProvider?.name ?? ""}
                        placeholder="anthropic"
                        disabled={Boolean(editingProvider)}
                        required
                      />
                    </Field>
                    <Field>
                      <FieldLabel htmlFor="prov-env">API Key Env Var</FieldLabel>
                      <Input
                        id="prov-env"
                        name="api_key_env"
                        className="font-mono text-xs"
                        defaultValue={editingProvider?.api_key_env ?? ""}
                        placeholder="ANTHROPIC_API_KEY"
                        required
                      />
                      {allowedSecrets.restricted && (
                        <FieldDescription>
                          Allowlist: {allowedSecrets.allowed_env_names.join(", ") || "none"}
                        </FieldDescription>
                      )}
                    </Field>
                    <Field>
                      <FieldLabel htmlFor="prov-cap">Max Concurrent</FieldLabel>
                      <Input
                        id="prov-cap"
                        name="max_concurrent_runs"
                        type="number"
                        min={1}
                        max={maxCeiling}
                        defaultValue={editingProvider?.max_concurrent_runs ?? 10}
                      />
                    </Field>
                    <Field>
                      <FieldLabel htmlFor="prov-backoff">Backoff Retries</FieldLabel>
                      <Input
                        id="prov-backoff"
                        name="backoff_max_retries"
                        type="number"
                        min={0}
                        max={20}
                        defaultValue={editingProvider?.backoff_max_retries ?? 5}
                      />
                    </Field>
                  </div>
                </FieldGroup>
                <div className="flex items-center justify-between">
                  <label className="inline-flex cursor-pointer items-center gap-2 text-xs">
                    <input
                      type="checkbox"
                      name="enabled"
                      defaultChecked={editingProvider?.enabled ?? true}
                    />
                    Enabled
                  </label>
                  <Button type="submit" size="sm" disabled={busy}>
                    {editingProvider ? "Update Provider" : "Save Provider"}
                  </Button>
                </div>
              </Form>
            </CardContent>
          </Card>
        </div>
      )}

      {/* TAB 4: HARNESSES */}
      {activeTab === "harnesses" && (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
          {harnesses.map((h) => (
            <Card key={h.name}>
              <CardHeader>
                <CardTitle className="mono">{h.name}</CardTitle>
                <CardDescription>ACP-only JSON-RPC 2.0 stdio harness</CardDescription>
              </CardHeader>
              <CardContent>
                <Form method="post" className="flex flex-col gap-3">
                  <input type="hidden" name="intent" value="update_harness" />
                  <input type="hidden" name="name" value={h.name} />
                  <FieldGroup>
                    <Field>
                      <FieldLabel htmlFor={`h-img-${h.name}`}>Sandbox Image</FieldLabel>
                      <Input
                        id={`h-img-${h.name}`}
                        name="image"
                        className="font-mono text-xs"
                        defaultValue={h.image}
                      />
                    </Field>
                    <div className="grid grid-cols-2 gap-3">
                      <Field>
                        <FieldLabel htmlFor={`h-to-${h.name}`}>Default Timeout (s)</FieldLabel>
                        <Input
                          id={`h-to-${h.name}`}
                          name="default_timeout_seconds"
                          type="number"
                          min={30}
                          max={14_400}
                          defaultValue={h.default_timeout_seconds}
                        />
                      </Field>
                      <Field>
                        <FieldLabel htmlFor={`h-mt-${h.name}`}>Max Turns / Stage</FieldLabel>
                        <Input
                          id={`h-mt-${h.name}`}
                          name="max_turns_per_stage"
                          type="number"
                          min={1}
                          max={500}
                          defaultValue={h.max_turns_per_stage}
                        />
                      </Field>
                    </div>
                  </FieldGroup>
                  <div className="flex items-center justify-between">
                    <label className="inline-flex cursor-pointer items-center gap-2 text-xs">
                      <input type="checkbox" name="enabled" defaultChecked={h.enabled} />
                      Enabled
                    </label>
                    <Button type="submit" size="sm" disabled={busy}>
                      Save Harness
                    </Button>
                  </div>
                </Form>
              </CardContent>
            </Card>
          ))}
        </div>
      )}

      {/* TAB 5: ALLOCATION RULES + SIMULATOR */}
      {activeTab === "allocations" && (
        <div className="flex flex-col gap-4">
          <AllocationSimulator repos={repos} />

          <Card>
            <CardHeader>
              <CardTitle>Priority Allocation Rules ({allocations.length})</CardTitle>
              <CardDescription>
                Lower priority number wins among matching enabled rules (ties break by specificity).
              </CardDescription>
            </CardHeader>
            <TableContainer>
              <Table>
                <TableHeader>
                  <TableRow className="hover:bg-transparent">
                    <TableHead>Priority</TableHead>
                    <TableHead>Stage</TableHead>
                    <TableHead>Scope (Repo / Mode / Domain / Label)</TableHead>
                    <TableHead>Target Agent</TableHead>
                    <TableHead>Status</TableHead>
                    <TableHead>Actions</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {allocations.map((r) => (
                    <TableRow key={r.id}>
                      <TableCell className="mono font-semibold">{r.priority}</TableCell>
                      <TableCell className="mono text-xs">{r.stage}</TableCell>
                      <TableCell className="mono text-xs text-muted-foreground">
                        {r.repo_id ? repoMap.get(r.repo_id)?.slug ?? `#${r.repo_id}` : "*"} ·{" "}
                        {r.mode ?? "*"} · domain={r.domain_tag ?? "*"} · label={r.label_tag ?? "*"}
                      </TableCell>
                      <TableCell className="mono text-xs">
                        {agentMap.get(r.agent_profile_id)?.slug ?? `#${r.agent_profile_id}`}
                      </TableCell>
                      <TableCell>
                        <Badge variant={r.enabled ? "success" : "danger"}>
                          {r.enabled ? "active" : "disabled"}
                        </Badge>
                      </TableCell>
                      <TableCell>
                        <div className="flex items-center gap-1.5">
                          <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            onClick={() => {
                              setEditingRule(r);
                              setAllocStage(r.stage);
                            }}
                          >
                            Edit
                          </Button>
                          <ConfirmActionButton
                            triggerAriaLabel={`Delete rule #${r.id}`}
                            triggerIcon={<Trash2 />}
                            variant="ghost"
                            size="icon-sm"
                            dialogTitle={`Delete allocation rule #${r.id}?`}
                            dialogDescription="Removes this routing rule immediately."
                            confirmLabel="Delete Rule"
                            onConfirm={() => {
                              const fd = new FormData();
                              fd.set("intent", "delete_allocation");
                              fd.set("rule_id", String(r.id));
                              deleteFetcher.submit(fd, { method: "post" });
                            }}
                          />
                        </div>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </TableContainer>
          </Card>

          <Card>
            <CardHeader className="flex flex-row items-center justify-between gap-2">
              <CardTitle>
                {editingRule ? `Edit Allocation Rule #${editingRule.id}` : "Add Allocation Rule"}
              </CardTitle>
              {editingRule && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => {
                    setEditingRule(null);
                    setAllocStage("build");
                  }}
                >
                  Cancel Edit
                </Button>
              )}
            </CardHeader>
            <CardContent>
              <Form key={editingRule?.id ?? "new"} method="post" className="flex flex-col gap-3">
                <input
                  type="hidden"
                  name="intent"
                  value={editingRule ? "update_allocation" : "create_allocation"}
                />
                {editingRule && <input type="hidden" name="rule_id" value={editingRule.id} />}
                <FieldGroup>
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-3 lg:grid-cols-6">
                    <Field>
                      <FieldLabel htmlFor="ar-stage">Stage</FieldLabel>
                      <NativeSelect
                        id="ar-stage"
                        name="stage"
                        value={allocStage}
                        onChange={(e) => setAllocStage(e.target.value as AllocationStage)}
                      >
                        {ALLOC_STAGES.map((st) => (
                          <option key={st} value={st}>
                            {st} ({STAGE_TO_AGENT_ROLE[st]})
                          </option>
                        ))}
                      </NativeSelect>
                    </Field>
                    <Field>
                      <FieldLabel htmlFor="ar-agent">Agent Profile</FieldLabel>
                      <NativeSelect
                        key={`ar-agent-${allocStage}-${editingRule?.id ?? "new"}`}
                        id="ar-agent"
                        name="agent_profile_id"
                        defaultValue={
                          editingRule &&
                          matchingAllocAgents.some((a) => a.id === editingRule.agent_profile_id)
                            ? String(editingRule.agent_profile_id)
                            : String(matchingAllocAgents[0]?.id ?? "")
                        }
                        required
                      >
                        {matchingAllocAgents.length === 0 ? (
                          <option value="">No {requiredAllocRole} agents</option>
                        ) : (
                          matchingAllocAgents.map((a) => (
                            <option key={a.id} value={a.id}>
                              {a.slug} ({a.role})
                            </option>
                          ))
                        )}
                      </NativeSelect>
                    </Field>
                    <Field>
                      <FieldLabel htmlFor="ar-repo">Repo</FieldLabel>
                      <NativeSelect
                        id="ar-repo"
                        name="repo_id"
                        defaultValue={editingRule?.repo_id ? String(editingRule.repo_id) : ""}
                      >
                        <option value="">Any</option>
                        {repos.map((r) => (
                          <option key={r.id} value={r.id}>
                            {r.slug}
                          </option>
                        ))}
                      </NativeSelect>
                    </Field>
                    <Field>
                      <FieldLabel htmlFor="ar-mode">Mode</FieldLabel>
                      <NativeSelect id="ar-mode" name="mode" defaultValue={editingRule?.mode ?? ""}>
                        <option value="">Any</option>
                        <option value="planned">planned</option>
                        <option value="direct">direct</option>
                        <option value="exploration">exploration</option>
                      </NativeSelect>
                    </Field>
                    <Field>
                      <FieldLabel htmlFor="ar-domain">Domain Tag</FieldLabel>
                      <Input
                        id="ar-domain"
                        name="domain_tag"
                        defaultValue={editingRule?.domain_tag ?? ""}
                        placeholder="*"
                      />
                    </Field>
                    <Field>
                      <FieldLabel htmlFor="ar-prio">Priority</FieldLabel>
                      <Input
                        id="ar-prio"
                        name="priority"
                        type="number"
                        defaultValue={editingRule?.priority ?? 50}
                      />
                    </Field>
                  </div>
                </FieldGroup>
                <div className="flex items-center justify-between gap-3">
                  <div className="flex items-center gap-4">
                    <Field className="w-[200px]">
                      <FieldLabel htmlFor="ar-label">Label Tag</FieldLabel>
                      <Input
                        id="ar-label"
                        name="label_tag"
                        defaultValue={editingRule?.label_tag ?? ""}
                        placeholder="security"
                      />
                    </Field>
                    <label className="mt-5 inline-flex cursor-pointer items-center gap-2 text-xs">
                      <input
                        type="checkbox"
                        name="enabled"
                        defaultChecked={editingRule?.enabled ?? true}
                      />
                      Enabled
                    </label>
                  </div>
                  <Button
                    type="submit"
                    size="sm"
                    disabled={busy || matchingAllocAgents.length === 0}
                  >
                    {editingRule ? "Update Rule" : "Add Rule"}
                  </Button>
                </div>
              </Form>
            </CardContent>
          </Card>
        </div>
      )}

      {/* TAB 6: SETTINGS & REPOS */}
      {activeTab === "settings" && (
        <div className="flex flex-col gap-4">
          <Card>
            <CardHeader>
              <CardTitle>Global Factory Settings (PostgreSQL 18)</CardTitle>
            </CardHeader>
            <CardContent>
              <Form method="post" className="flex flex-col gap-3">
                <input type="hidden" name="intent" value="update_settings" />
                <FieldGroup>
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                    <Field>
                      <FieldLabel htmlFor="set-name">Factory Name</FieldLabel>
                      <Input id="set-name" name="factory_name" defaultValue={settings.factory_name} required />
                    </Field>
                    <Field>
                      <FieldLabel htmlFor="set-ref">Default Base Ref</FieldLabel>
                      <Input id="set-ref" name="base_ref" className="font-mono text-xs" defaultValue={settings.base_ref} required />
                    </Field>
                  </div>
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                    <Field>
                      <FieldLabel htmlFor="set-taddr">Temporal Address</FieldLabel>
                      <Input id="set-taddr" name="temporal_address" className="font-mono text-xs" defaultValue={settings.temporal_address} />
                    </Field>
                    <Field>
                      <FieldLabel htmlFor="set-tns">Temporal Namespace</FieldLabel>
                      <Input id="set-tns" name="temporal_namespace" className="font-mono text-xs" defaultValue={settings.temporal_namespace} />
                    </Field>
                    <Field>
                      <FieldLabel htmlFor="set-tq">Temporal Task Queue</FieldLabel>
                      <Input id="set-tq" name="temporal_task_queue" className="font-mono text-xs" defaultValue={settings.temporal_task_queue} />
                    </Field>
                  </div>
                  <Field>
                    <FieldLabel htmlFor="set-prot">Protected Paths (comma-separated)</FieldLabel>
                    <Textarea id="set-prot" name="protected_paths" className="min-h-[60px] font-mono text-xs" defaultValue={settings.protected_paths.join(", ")} />
                  </Field>
                  <Field>
                    <FieldLabel htmlFor="set-egress">Allowed Egress Hosts (comma-separated)</FieldLabel>
                    <Input id="set-egress" name="allowed_egress_hosts" className="font-mono text-xs" defaultValue={settings.allowed_egress_hosts.join(", ")} />
                  </Field>
                  <div className="flex flex-wrap gap-4">
                    <label className="inline-flex cursor-pointer items-center gap-2 text-xs">
                      <input type="checkbox" name="strict_drift" defaultChecked={settings.strict_drift} />
                      Strict drift gate
                    </label>
                    <label className="inline-flex cursor-pointer items-center gap-2 text-xs">
                      <input type="checkbox" name="fail_on_warnings" defaultChecked={settings.fail_on_warnings} />
                      Fail on warnings
                    </label>
                  </div>
                </FieldGroup>
                <div className="flex justify-end">
                  <Button type="submit" size="sm" disabled={busy}>
                    Save Settings
                  </Button>
                </div>
              </Form>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Managed Repositories ({repos.length})</CardTitle>
            </CardHeader>
            <TableContainer>
              <Table>
                <TableHeader>
                  <TableRow className="hover:bg-transparent">
                    <TableHead>Slug</TableHead>
                    <TableHead>Forge / Branch</TableHead>
                    <TableHead>Clone URL</TableHead>
                    <TableHead>Token Env Ref</TableHead>
                    <TableHead>Status</TableHead>
                    <TableHead>Actions</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {repos.map((r) => (
                    <TableRow key={r.id}>
                      <TableCell className="mono font-semibold">{r.slug}</TableCell>
                      <TableCell className="mono text-xs">
                        {r.forge} · {r.default_branch}
                      </TableCell>
                      <TableCell className="mono max-w-[240px] truncate text-xs">
                        {r.clone_url ?? "—"}
                      </TableCell>
                      <TableCell className="mono text-xs">{r.token_env ?? "default"}</TableCell>
                      <TableCell>
                        <Badge variant={r.enabled ? "success" : "danger"}>
                          {r.enabled ? "enabled" : "disabled"}
                        </Badge>
                      </TableCell>
                      <TableCell>
                        <div className="flex items-center gap-1.5">
                          <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            onClick={() => setEditingRepo(r)}
                          >
                            Edit
                          </Button>
                          <ConfirmActionButton
                            triggerAriaLabel={`Delete repo ${r.slug}`}
                            triggerIcon={<Trash2 />}
                            variant="ghost"
                            size="icon-sm"
                            dialogTitle={`Delete repository '${r.slug}'?`}
                            dialogDescription="Removes this repository record if no tickets block deletion."
                            confirmLabel="Delete Repo"
                            onConfirm={() => {
                              const fd = new FormData();
                              fd.set("intent", "delete_repo");
                              fd.set("repo_id", String(r.id));
                              deleteFetcher.submit(fd, { method: "post" });
                            }}
                          />
                        </div>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </TableContainer>
            <CardContent className="border-t border-border pt-4">
              <div className="mb-3 flex items-center justify-between gap-2">
                <h3 className="m-0 text-sm font-semibold">
                  {editingRepo ? `Edit Repository: ${editingRepo.slug}` : "Register Repository"}
                </h3>
                {editingRepo && (
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={() => setEditingRepo(null)}
                  >
                    Cancel Edit
                  </Button>
                )}
              </div>
              <Form key={editingRepo?.id ?? "new"} method="post" className="flex flex-col gap-3">
                <input type="hidden" name="intent" value="save_repo" />
                {editingRepo && <input type="hidden" name="repo_id" value={editingRepo.id} />}
                <FieldGroup>
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                    <Field>
                      <FieldLabel htmlFor="repo-slug">Slug (owner/name)</FieldLabel>
                      <Input
                        id="repo-slug"
                        name="slug"
                        defaultValue={editingRepo?.slug ?? ""}
                        placeholder="org/service"
                        readOnly={Boolean(editingRepo)}
                        required
                      />
                    </Field>
                    <Field>
                      <FieldLabel htmlFor="repo-forge">Forge</FieldLabel>
                      <NativeSelect
                        id="repo-forge"
                        name="forge"
                        defaultValue={editingRepo?.forge ?? "github"}
                      >
                        <option value="github">github</option>
                        <option value="gitlab">gitlab</option>
                        <option value="bare_git">bare_git</option>
                      </NativeSelect>
                    </Field>
                    <Field>
                      <FieldLabel htmlFor="repo-branch">Default Branch</FieldLabel>
                      <Input
                        id="repo-branch"
                        name="default_branch"
                        defaultValue={editingRepo?.default_branch ?? "main"}
                      />
                    </Field>
                  </div>
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                    <Field>
                      <FieldLabel htmlFor="repo-clone">Clone URL (HTTPS)</FieldLabel>
                      <Input
                        id="repo-clone"
                        name="clone_url"
                        className="font-mono text-xs"
                        defaultValue={editingRepo?.clone_url ?? ""}
                        placeholder="https://github.com/org/service.git"
                      />
                    </Field>
                    <Field>
                      <FieldLabel htmlFor="repo-api-base">API Base URL (self-hosted)</FieldLabel>
                      <Input
                        id="repo-api-base"
                        name="api_base_url"
                        className="font-mono text-xs"
                        defaultValue={editingRepo?.api_base_url ?? ""}
                        placeholder="https://gitlab.example.com/api/v4"
                      />
                    </Field>
                  </div>
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                    <Field>
                      <FieldLabel htmlFor="repo-tok">Token Env Var</FieldLabel>
                      <Input
                        id="repo-tok"
                        name="token_env"
                        className="font-mono text-xs"
                        defaultValue={editingRepo?.token_env ?? ""}
                        placeholder="GITHUB_TOKEN"
                      />
                      {allowedSecrets.restricted && (
                        <FieldDescription>
                          Allowlist: {allowedSecrets.allowed_env_names.join(", ") || "none"}
                        </FieldDescription>
                      )}
                    </Field>
                    <Field>
                      <FieldLabel htmlFor="repo-wh">Webhook Secret Env Var</FieldLabel>
                      <Input
                        id="repo-wh"
                        name="webhook_secret_env"
                        className="font-mono text-xs"
                        defaultValue={editingRepo?.webhook_secret_env ?? ""}
                        placeholder="GITHUB_WEBHOOK_SECRET"
                      />
                    </Field>
                  </div>
                </FieldGroup>
                <div className="flex items-center justify-between">
                  <label className="inline-flex cursor-pointer items-center gap-2 text-xs">
                    <input
                      type="checkbox"
                      name="enabled"
                      defaultChecked={editingRepo?.enabled ?? true}
                    />
                    Enabled
                  </label>
                  <Button type="submit" size="sm" disabled={busy}>
                    {editingRepo ? "Update Repository" : "Register Repository"}
                  </Button>
                </div>
              </Form>
            </CardContent>
          </Card>
        </div>
      )}

      {editingAgent && (
        <AgentEditorSheet
          agent={editingAgent === "new" ? null : editingAgent}
          harnesses={harnesses}
          providers={providers}
          mcps={mcps}
          ceiling={maxCeiling}
          onClose={() => setEditingAgent(null)}
        />
      )}

      {editingMcp && (
        <McpEditorSheet
          mcp={editingMcp === "new" ? null : editingMcp}
          allowedEnvs={allowedSecrets}
          onClose={() => setEditingMcp(null)}
        />
      )}

      {activeHistoryAgent && (
        <RevisionHistorySheet
          kind="agent"
          entityId={activeHistoryAgent.id}
          entityLabel={activeHistoryAgent.slug}
          currentVersion={activeHistoryAgent.version}
          currentSnapshot={{
            slug: activeHistoryAgent.slug,
            display_name: activeHistoryAgent.display_name,
            role: activeHistoryAgent.role,
            harness_name: activeHistoryAgent.harness_name,
            provider_name: activeHistoryAgent.provider_name,
            model: activeHistoryAgent.model,
            max_concurrent_runs: activeHistoryAgent.max_concurrent_runs,
            prompt_body: activeHistoryAgent.prompt_body,
            allowed_builtins: activeHistoryAgent.allowed_builtins,
            allowed_tool_kinds: activeHistoryAgent.allowed_tool_kinds,
            mcps: activeHistoryAgent.mcps.map((m) => ({
              mcp_server_id: m.mcp_server_id,
              allowed_tools: m.allowed_tools,
            })),
            enabled: activeHistoryAgent.enabled,
          }}
          onRollbackSuccess={(msg) => setBanner({ kind: "success", message: msg })}
          onClose={() => setHistoryTarget(null)}
        />
      )}
      {activeHistoryMcp && (
        <RevisionHistorySheet
          kind="mcp"
          entityId={activeHistoryMcp.id}
          entityLabel={activeHistoryMcp.slug}
          currentVersion={activeHistoryMcp.version}
          currentSnapshot={{
            slug: activeHistoryMcp.slug,
            display_name: activeHistoryMcp.display_name,
            transport: activeHistoryMcp.transport,
            url: activeHistoryMcp.url,
            allow_private_host: activeHistoryMcp.allow_private_host,
            auth_header_name: activeHistoryMcp.auth_header_name,
            auth_token_env: activeHistoryMcp.auth_token_env,
            risk_level: activeHistoryMcp.risk_level,
            declared_tools: activeHistoryMcp.declared_tools,
            enabled: activeHistoryMcp.enabled,
          }}
          onRollbackSuccess={(msg) => setBanner({ kind: "success", message: msg })}
          onClose={() => setHistoryTarget(null)}
        />
      )}
    </>
  );
}
