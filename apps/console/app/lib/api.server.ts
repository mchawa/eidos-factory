import type {
  AgentProfileRecord,
  AllocationPreviewPayload,
  AllocationRuleRecord,
  AllocationStage,
  AllowedSecretsPayload,
  AuditEventItem,
  BlastRadiusPreviewPayload,
  CircuitBreakerSnapshot,
  DeploymentMode,
  FactorySettingsRecord,
  HarnessRecord,
  LockGraphPayload,
  ManagedRepoRecord,
  McpRiskLevel,
  McpServerRecord,
  McpTransport,
  OverviewPayload,
  ProviderRecord,
  ReadinessPayload,
  RemoteIndexConfig,
  RemoteIndexPayload,
  RemoteIndexRebuildResponse,
  RemoteIndexSettingsUpdateResponse,
  RemoteIndexSyncResult,
  RevisionRecord,
  SanitizedConfigPayload,
  SetupStatusPayload,
  TicketDetailPayload,
  TicketItem,
  TicketMode,
  UtilizationPayload,
  WaveBatchItem,
  WaveTriggerReceipt,
} from "./types";

export interface RepoMutationInput {
  slug?: string;
  forge?: "github" | "gitlab" | "bare_git";
  default_branch?: string;
  clone_url?: string | null;
  token_env?: string | null;
  webhook_secret_env?: string | null;
  api_base_url?: string | null;
  enabled?: boolean;
  index_enabled?: boolean;
  index_history_depth?: number | null;
  index_max_snapshots?: number | null;
  [key: string]: unknown;
}

export class ConsoleApiError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ConsoleApiError";
    this.status = status;
  }
}

export interface ConsoleApiClientOptions {
  baseUrl?: string;
  apiToken?: string;
  actor?: string;
  fetchImpl?: typeof fetch;
}

export class ConsoleApiClient {
  private readonly baseUrl: string;
  private readonly apiToken: string;
  private readonly actor: string;
  private readonly fetchImpl: typeof fetch;

  constructor(options: ConsoleApiClientOptions = {}) {
    this.baseUrl = (options.baseUrl || process.env.CONSOLE_API_URL || "http://127.0.0.1:8082").replace(/\/+$/, "");
    this.apiToken = (options.apiToken ?? process.env.FACTORY_API_TOKEN ?? "").trim();
    this.actor = (options.actor || "console-operator").trim() || "console-operator";
    this.fetchImpl = options.fetchImpl || fetch;
  }

  private headers(extra: Record<string, string> = {}): Record<string, string> {
    if (!this.apiToken) {
      throw new ConsoleApiError("FACTORY_API_TOKEN is not configured on the console server.", 503);
    }
    return {
      Authorization: `Bearer ${this.apiToken}`,
      "X-Factory-Actor": this.actor,
      ...extra,
    };
  }

  private async requestJson<T>(path: string, init: RequestInit = {}): Promise<T> {
    let response: Response;
    try {
      response = await this.fetchImpl(`${this.baseUrl}${path}`, {
        ...init,
        headers: this.headers({
          ...(init.body ? { "Content-Type": "application/json" } : {}),
          ...(init.headers as Record<string, string> | undefined),
        }),
      });
    } catch (err) {
      const detail = err instanceof Error ? err.message : "upstream unreachable";
      throw new ConsoleApiError(`Console API unreachable: ${detail}`, 503);
    }

    const text = await response.text();
    let parsed: Record<string, unknown> = {};
    if (text) {
      try {
        parsed = JSON.parse(text) as Record<string, unknown>;
      } catch {
        parsed = { error: text.slice(0, 200) };
      }
    }

    if (!response.ok) {
      const errMsg = typeof parsed.error === "string" ? parsed.error : `Console API error (${response.status})`;
      throw new ConsoleApiError(errMsg, response.status);
    }
    return parsed as T;
  }

  async openEventsStream(signal?: AbortSignal): Promise<Response> {
    return this.fetchImpl(`${this.baseUrl}/v1/events/stream`, {
      method: "GET",
      headers: this.headers({ Accept: "text/event-stream" }),
      signal,
    });
  }

  getOverview(repoId?: number | null): Promise<OverviewPayload> {
    const qs = repoId ? `?repo_id=${repoId}` : "";
    return this.requestJson<OverviewPayload>(`/v1/overview${qs}`);
  }

  getConfig(): Promise<SanitizedConfigPayload> {
    return this.requestJson<SanitizedConfigPayload>("/v1/config");
  }

  getReadiness(params: {
    repoId?: number | null;
    currentConcurrency?: number;
    minSamples?: number;
    minMergeRate?: number;
  } = {}): Promise<ReadinessPayload> {
    const qs = new URLSearchParams();
    if (params.repoId) qs.set("repo_id", String(params.repoId));
    if (params.currentConcurrency) qs.set("current_concurrency", String(params.currentConcurrency));
    if (params.minSamples) qs.set("min_samples", String(params.minSamples));
    if (params.minMergeRate) qs.set("min_merge_rate", String(params.minMergeRate));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return this.requestJson<ReadinessPayload>(`/v1/metrics/readiness${suffix}`);
  }

  listTickets(params: {
    repoId?: number | null;
    state?: string;
    mode?: string;
    q?: string;
    limit?: number;
    offset?: number;
  } = {}): Promise<{ items: TicketItem[]; total: number; limit: number; offset: number }> {
    const qs = new URLSearchParams();
    if (params.repoId) qs.set("repo_id", String(params.repoId));
    if (params.state) qs.set("state", params.state);
    if (params.mode) qs.set("mode", params.mode);
    if (params.q) qs.set("q", params.q);
    if (params.limit) qs.set("limit", String(params.limit));
    if (params.offset) qs.set("offset", String(params.offset));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return this.requestJson(`/v1/tickets${suffix}`);
  }

  getTicketDetail(ticketId: number): Promise<TicketDetailPayload> {
    return this.requestJson<TicketDetailPayload>(`/v1/tickets/${ticketId}`);
  }

  submitTicket(input: {
    repo_id: number;
    title: string;
    body: string;
    mode: TicketMode;
    provider?: string | null;
    model?: string | null;
    priority: number;
    file_paths: string[];
    domain_tag?: string | null;
    labels?: string[];
    agent_overrides?: Record<string, number>;
  }): Promise<{ ticket: TicketItem; workflow_id: string }> {
    const body: Record<string, unknown> = {
      repo_id: input.repo_id,
      title: input.title,
      body: input.body,
      mode: input.mode,
      priority: input.priority,
      file_paths: input.file_paths,
    };
    if (input.provider) body.provider = input.provider;
    if (input.model) body.model = input.model;
    if (input.domain_tag) body.domain_tag = input.domain_tag;
    if (input.labels && input.labels.length > 0) body.labels = input.labels;
    if (input.agent_overrides && Object.keys(input.agent_overrides).length > 0) {
      body.agent_overrides = input.agent_overrides;
    }
    return this.requestJson("/v1/tickets", {
      method: "POST",
      body: JSON.stringify(body),
    });
  }

  approveSpec(
    ticketId: number,
    input: { contract_hash: string; post_forge_status?: boolean },
  ): Promise<{ approved: boolean; ticket: TicketItem; forge_status_posted: boolean }> {
    return this.requestJson(`/v1/tickets/${ticketId}/approve-spec`, {
      method: "POST",
      body: JSON.stringify(input),
    });
  }

  cancelTicket(
    ticketId: number,
    reason = "",
  ): Promise<{ ticket: TicketItem; released_locks: number; workflow_cancelled: boolean }> {
    return this.requestJson(`/v1/tickets/${ticketId}/cancel`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    });
  }

  retryTicket(
    ticketId: number,
    input: { provider?: string; model?: string } = {},
  ): Promise<{ ticket: TicketItem; workflow_id: string }> {
    return this.requestJson(`/v1/tickets/${ticketId}/retry`, {
      method: "POST",
      body: JSON.stringify(input),
    });
  }

  releaseTicketLocks(ticketId: number, reason = ""): Promise<{ ticket_id: number; released_count: number }> {
    return this.requestJson(`/v1/tickets/${ticketId}/release-locks`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    });
  }

  updateTicketFlags(
    ticketId: number,
    input: { missed_conflict?: boolean; reverted?: boolean },
  ): Promise<{ ticket: TicketItem }> {
    return this.requestJson(`/v1/tickets/${ticketId}/flags`, {
      method: "POST",
      body: JSON.stringify(input),
    });
  }

  getLockGraph(repoId?: number | null): Promise<LockGraphPayload> {
    const qs = repoId ? `?repo_id=${repoId}` : "";
    return this.requestJson<LockGraphPayload>(`/v1/locks${qs}`);
  }

  listWaves(params: { repoId?: number | null; state?: string; limit?: number } = {}): Promise<{
    items: WaveBatchItem[];
    total: number;
  }> {
    const qs = new URLSearchParams();
    if (params.repoId) qs.set("repo_id", String(params.repoId));
    if (params.state) qs.set("state", params.state);
    if (params.limit) qs.set("limit", String(params.limit));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return this.requestJson(`/v1/waves${suffix}`);
  }

  triggerWaveMerge(input: {
    repo_id?: number;
    wave_prefix?: string;
    max_batch_size?: number;
    check_baseline?: boolean;
  } = {}): Promise<WaveTriggerReceipt> {
    return this.requestJson<WaveTriggerReceipt>("/v1/waves/run", {
      method: "POST",
      body: JSON.stringify(input),
    });
  }

  previewBlastRadius(input: {
    target: string;
    depth?: number;
    min_confidence?: "observed" | "derived" | "inferred";
    repo_id?: number;
  }): Promise<BlastRadiusPreviewPayload> {
    return this.requestJson<BlastRadiusPreviewPayload>("/v1/blast-radius", {
      method: "POST",
      body: JSON.stringify(input),
    });
  }

  tripCircuitBreaker(reason: string): Promise<CircuitBreakerSnapshot> {
    return this.requestJson<CircuitBreakerSnapshot>("/v1/circuit-breaker/trip", {
      method: "POST",
      body: JSON.stringify({ reason }),
    });
  }

  resetCircuitBreaker(reason: string): Promise<CircuitBreakerSnapshot> {
    return this.requestJson<CircuitBreakerSnapshot>("/v1/circuit-breaker/reset", {
      method: "POST",
      body: JSON.stringify({ reason }),
    });
  }

  triggerDeltaArchive(input: {
    repo_id: number;
    keep_recent: number;
  }): Promise<{ workflow_id: string; repo_id: number; repo_slug: string; keep_recent: number }> {
    return this.requestJson("/v1/maintenance/archive", {
      method: "POST",
      body: JSON.stringify(input),
    });
  }

  listAuditEvents(params: {
    ticketId?: number;
    actor?: string;
    eventType?: string;
    limit?: number;
    offset?: number;
  } = {}): Promise<{ items: AuditEventItem[]; total: number; limit: number; offset: number }> {
    const qs = new URLSearchParams();
    if (params.ticketId) qs.set("ticket_id", String(params.ticketId));
    if (params.actor) qs.set("actor", params.actor);
    if (params.eventType) qs.set("event_type", params.eventType);
    if (params.limit) qs.set("limit", String(params.limit));
    if (params.offset) qs.set("offset", String(params.offset));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return this.requestJson(`/v1/audit-events${suffix}`);
  }

  getSetupStatus(): Promise<SetupStatusPayload> {
    return this.requestJson<SetupStatusPayload>("/v1/setup/status");
  }

  completeSetup(input: {
    factory_name?: string;
    deployment_mode?: DeploymentMode;
    model?: string | null;
    remote_index_config?: Partial<RemoteIndexConfig>;
    repository?: {
      slug: string;
      forge: "github" | "gitlab" | "bare_git";
      default_branch: string;
      clone_url?: string | null;
      token_env?: string | null;
      webhook_secret_env?: string | null;
      api_base_url?: string | null;
      index_enabled?: boolean;
      index_history_depth?: number | null;
      index_max_snapshots?: number | null;
    };
    provider?: {
      name: string;
      api_key_env: string;
      max_concurrent_runs: number;
      backoff_max_retries: number;
    };
  }): Promise<{
    setup_completed: boolean;
    settings: FactorySettingsRecord;
    repository?: ManagedRepoRecord | null;
    provider?: ProviderRecord | null;
    index_sync?: RemoteIndexSyncResult;
  }> {
    return this.requestJson("/v1/setup/complete", {
      method: "POST",
      body: JSON.stringify(input),
    });
  }

  getAllowedSecrets(): Promise<AllowedSecretsPayload> {
    return this.requestJson<AllowedSecretsPayload>("/v1/secrets/allowed");
  }

  getSettings(): Promise<FactorySettingsRecord> {
    return this.requestJson<FactorySettingsRecord>("/v1/settings");
  }

  updateSettings(input: Partial<Record<string, unknown>>): Promise<FactorySettingsRecord> {
    return this.requestJson<FactorySettingsRecord>("/v1/settings", {
      method: "PUT",
      body: JSON.stringify(input),
    });
  }

  listRepos(): Promise<{ items: ManagedRepoRecord[] }> {
    return this.requestJson<{ items: ManagedRepoRecord[] }>("/v1/repos");
  }

  createRepo(input: RepoMutationInput): Promise<ManagedRepoRecord> {
    return this.requestJson<ManagedRepoRecord>("/v1/repos", {
      method: "POST",
      body: JSON.stringify(input),
    });
  }

  updateRepo(repoId: number, input: RepoMutationInput): Promise<ManagedRepoRecord> {
    return this.requestJson<ManagedRepoRecord>(`/v1/repos/${repoId}`, {
      method: "PUT",
      body: JSON.stringify(input),
    });
  }

  deleteRepo(repoId: number): Promise<{ deleted: boolean; repo_id: number }> {
    return this.requestJson(`/v1/repos/${repoId}`, { method: "DELETE" });
  }

  getRemoteIndex(): Promise<RemoteIndexPayload> {
    return this.requestJson<RemoteIndexPayload>("/v1/remote-index");
  }

  updateRemoteIndexSettings(
    payload: Partial<RemoteIndexConfig> & { deployment_mode?: DeploymentMode },
  ): Promise<RemoteIndexSettingsUpdateResponse> {
    return this.requestJson<RemoteIndexSettingsUpdateResponse>("/v1/remote-index/settings", {
      method: "PUT",
      body: JSON.stringify(payload),
    });
  }

  syncRemoteIndex(): Promise<RemoteIndexSyncResult> {
    return this.requestJson<RemoteIndexSyncResult>("/v1/remote-index/sync", {
      method: "POST",
      body: JSON.stringify({}),
    });
  }

  rebuildRemoteIndexRepo(
    repoId: number,
    payload: { sha?: string; branch?: string; wait?: boolean } = {},
  ): Promise<RemoteIndexRebuildResponse> {
    return this.requestJson<RemoteIndexRebuildResponse>(`/v1/remote-index/repos/${repoId}/rebuild`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  listProviders(): Promise<{ items: ProviderRecord[] }> {
    return this.requestJson<{ items: ProviderRecord[] }>("/v1/providers");
  }

  createProvider(input: {
    name: string;
    api_key_env: string;
    max_concurrent_runs: number;
    backoff_max_retries: number;
    enabled?: boolean;
  }): Promise<ProviderRecord> {
    return this.requestJson<ProviderRecord>("/v1/providers", {
      method: "POST",
      body: JSON.stringify(input),
    });
  }

  updateProvider(name: string, input: Record<string, unknown>): Promise<ProviderRecord> {
    return this.requestJson<ProviderRecord>(`/v1/providers/${encodeURIComponent(name)}`, {
      method: "PUT",
      body: JSON.stringify(input),
    });
  }

  deleteProvider(name: string): Promise<{ deleted: boolean; name: string }> {
    return this.requestJson(`/v1/providers/${encodeURIComponent(name)}`, { method: "DELETE" });
  }

  listHarnesses(): Promise<{ items: HarnessRecord[] }> {
    return this.requestJson<{ items: HarnessRecord[] }>("/v1/harnesses");
  }

  updateHarness(name: string, input: Record<string, unknown>): Promise<HarnessRecord> {
    return this.requestJson<HarnessRecord>(`/v1/harnesses/${encodeURIComponent(name)}`, {
      method: "PUT",
      body: JSON.stringify(input),
    });
  }

  listMcps(): Promise<{ items: McpServerRecord[] }> {
    return this.requestJson<{ items: McpServerRecord[] }>("/v1/mcps");
  }

  createMcp(input: {
    slug: string;
    display_name: string;
    transport: McpTransport;
    url: string;
    allow_private_host: boolean;
    auth_header_name?: string | null;
    auth_token_env?: string | null;
    risk_level: McpRiskLevel;
    declared_tools: string[];
    enabled: boolean;
    change_summary?: string;
  }): Promise<McpServerRecord> {
    return this.requestJson<McpServerRecord>("/v1/mcps", {
      method: "POST",
      body: JSON.stringify(input),
    });
  }

  updateMcp(mcpId: number, input: Record<string, unknown>): Promise<McpServerRecord> {
    return this.requestJson<McpServerRecord>(`/v1/mcps/${mcpId}`, {
      method: "PUT",
      body: JSON.stringify(input),
    });
  }

  deleteMcp(mcpId: number): Promise<{ deleted: boolean; mcp_id: number }> {
    return this.requestJson(`/v1/mcps/${mcpId}`, { method: "DELETE" });
  }

  listMcpRevisions(mcpId: number): Promise<{ items: RevisionRecord[] }> {
    return this.requestJson<{ items: RevisionRecord[] }>(`/v1/mcps/${mcpId}/revisions`);
  }

  rollbackMcp(mcpId: number, version: number): Promise<McpServerRecord> {
    return this.requestJson<McpServerRecord>(`/v1/mcps/${mcpId}/rollback`, {
      method: "POST",
      body: JSON.stringify({ target_version: version }),
    });
  }

  getAgentsUtilization(): Promise<UtilizationPayload> {
    return this.requestJson<UtilizationPayload>("/v1/agents/utilization");
  }

  listAgents(): Promise<{ items: AgentProfileRecord[] }> {
    return this.requestJson<{ items: AgentProfileRecord[] }>("/v1/agents");
  }

  createAgent(input: Record<string, unknown>): Promise<AgentProfileRecord> {
    return this.requestJson<AgentProfileRecord>("/v1/agents", {
      method: "POST",
      body: JSON.stringify(input),
    });
  }

  updateAgent(agentId: number, input: Record<string, unknown>): Promise<AgentProfileRecord> {
    return this.requestJson<AgentProfileRecord>(`/v1/agents/${agentId}`, {
      method: "PUT",
      body: JSON.stringify(input),
    });
  }

  deleteAgent(agentId: number): Promise<{ deleted: boolean; agent_id: number }> {
    return this.requestJson(`/v1/agents/${agentId}`, { method: "DELETE" });
  }

  listAgentRevisions(agentId: number): Promise<{ items: RevisionRecord[] }> {
    return this.requestJson<{ items: RevisionRecord[] }>(`/v1/agents/${agentId}/revisions`);
  }

  rollbackAgent(agentId: number, version: number): Promise<AgentProfileRecord> {
    return this.requestJson<AgentProfileRecord>(`/v1/agents/${agentId}/rollback`, {
      method: "POST",
      body: JSON.stringify({ target_version: version }),
    });
  }

  listAllocations(): Promise<{ items: AllocationRuleRecord[] }> {
    return this.requestJson<{ items: AllocationRuleRecord[] }>("/v1/allocations");
  }

  createAllocation(input: {
    stage: AllocationStage;
    repo_id: number | null;
    mode: TicketMode | null;
    domain_tag: string | null;
    label_tag: string | null;
    priority: number;
    agent_profile_id: number;
    enabled: boolean;
  }): Promise<AllocationRuleRecord> {
    return this.requestJson<AllocationRuleRecord>("/v1/allocations", {
      method: "POST",
      body: JSON.stringify(input),
    });
  }

  updateAllocation(ruleId: number, input: Record<string, unknown>): Promise<AllocationRuleRecord> {
    return this.requestJson<AllocationRuleRecord>(`/v1/allocations/${ruleId}`, {
      method: "PUT",
      body: JSON.stringify(input),
    });
  }

  deleteAllocation(ruleId: number): Promise<{ deleted: boolean; rule_id: number }> {
    return this.requestJson(`/v1/allocations/${ruleId}`, { method: "DELETE" });
  }

  previewAllocation(input: {
    repo_id?: number | null;
    mode: TicketMode;
    domain_tag?: string | null;
    labels?: string[];
  }): Promise<AllocationPreviewPayload> {
    return this.requestJson<AllocationPreviewPayload>("/v1/allocations/preview", {
      method: "POST",
      body: JSON.stringify(input),
    });
  }
}

export function createConsoleApiClient(options: ConsoleApiClientOptions = {}): ConsoleApiClient {
  return new ConsoleApiClient(options);
}
