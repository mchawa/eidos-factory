export type TicketMode = "planned" | "direct" | "exploration";

export type TicketState =
  | "queued"
  | "triaging"
  | "planning"
  | "awaiting_spec_approval"
  | "waiting_lock"
  | "building"
  | "verifying"
  | "reviewing"
  | "awaiting_merge"
  | "merging"
  | "merged"
  | "blocked"
  | "failed"
  | "cancelled";

export type BreakerState = "closed" | "open" | "half_open";
export type WaveBatchState = "assembling" | "testing" | "bisecting" | "merged" | "aborted";
export type DeploymentMode = "full" | "index_only";

export interface RemoteIndexConfig {
  enable_embeddings: boolean;
  history_depth: number;
  max_snapshots: number;
  poll_interval_seconds: number;
  public_url: string | null;
}

export interface RepoSnapshotStatus {
  latest_sha: string | null;
  latest_built_at: string | null;
  snapshot_count: number;
  schema_version: string | null;
  embedding_schema_version: string | null;
  has_embeddings: boolean;
  embedding_warning: string | null;
  rebuilding: boolean;
  last_error: string | null;
}

export interface RemoteIndexEmbeddingsStatus {
  enabled: boolean;
  ready: boolean;
  model_id?: string | null;
  embedding_dim?: number | null;
  model_dir?: string | null;
  last_error?: string | null;
}

export interface RemoteIndexSyncResult {
  synced: boolean;
  configured?: boolean;
  error?: string | null;
  status?: Record<string, unknown> | null;
}

export interface RemoteIndexSettingsUpdateResponse {
  deployment_mode: DeploymentMode;
  settings: RemoteIndexConfig;
  sync: RemoteIndexSyncResult;
}

export interface RemoteIndexRebuildResponse {
  status: string;
  repo_id: number;
  requested_sha: string | null;
  manifest: Record<string, unknown> | null;
}

export interface RepoSummary {
  id: number;
  slug: string;
  forge: "github" | "gitlab" | "bare_git";
  default_branch: string;
  indexed_main_sha: string | null;
  index_enabled?: boolean;
  index_history_depth?: number | null;
  index_max_snapshots?: number | null;
  created_at: string;
}

export interface CircuitBreakerSnapshot {
  state: BreakerState;
  manual_override: boolean;
  failure_rate: number;
  reason: string | null;
  updated_by: string | null;
  updated_at: string | null;
}

export interface ProviderUtilization {
  provider: string;
  active_runs: number;
  max_concurrent_runs: number;
  utilization: number;
}

export interface FunnelStep {
  state: TicketState;
  count: number;
}

export interface OverviewPayload {
  factory_name: string;
  deployment_mode?: DeploymentMode;
  index_service_configured?: boolean;
  repo_id: number | null;
  repos: RepoSummary[];
  total_tickets: number;
  active_tickets: number;
  awaiting_spec_approval: number;
  waiting_lock: number;
  merged_tickets: number;
  failed_tickets: number;
  funnel: FunnelStep[];
  active_locks: number;
  held_locks: number;
  waiting_locks: number;
  active_waves: number;
  total_waves: number;
  providers: ProviderUtilization[];
  circuit_breaker: CircuitBreakerSnapshot;
  generated_at: string;
}

export interface ReadinessMetrics {
  total_tickets: number;
  merged_tickets: number;
  merge_success_rate: number | null;
  p50_wave_latency_seconds: number | null;
  p95_wave_latency_seconds: number | null;
  missed_conflict_rate: number | null;
  revert_rate: number | null;
  holdout_runs: number;
  holdout_failure_rate: number | null;
  tokens_per_merged_pr: number | null;
  compute_seconds_per_merged_pr: number | null;
}

export interface RampDecision {
  action: "promote" | "hold" | "rollback";
  current_concurrency: number;
  recommended_concurrency: number;
  reasons: string[];
  metrics: ReadinessMetrics;
}

export interface ReadinessPayload {
  ladder: number[];
  decision: RampDecision;
  thresholds: {
    min_sample_size: number;
    min_merge_success_rate: number;
    max_missed_conflict_rate: number;
    max_revert_rate: number;
    max_holdout_failure_rate: number;
    max_p95_wave_latency_seconds: number | null;
  };
  circuit_breaker: CircuitBreakerSnapshot;
}

export interface TicketLockSummary {
  scope_kind: "entity_direct" | "entity_blast_radius" | "file_path";
  scope_key: string;
  operation: "add" | "modify" | "remove" | "deprecate" | "read_guard";
  lock_state: "declared" | "held" | "released";
  repo_id?: number;
  ticket_id?: number;
  updated_at?: string;
}

export interface TicketItem {
  id: number;
  repo_id: number;
  repo_slug: string;
  forge: string | null;
  parent_ticket_id: number | null;
  external_forge: string | null;
  external_issue_id: string | null;
  title: string;
  body: string;
  mode: TicketMode;
  state: TicketState;
  branch_name: string | null;
  pr_number: number | null;
  pr_url: string | null;
  exp_id: string | null;
  dlt_id: string | null;
  base_commit_sha: string | null;
  approved_contract_hash: string | null;
  approved_by: string | null;
  approved_at: string | null;
  priority: number;
  attempts: number;
  max_attempts: number;
  created_at: string;
  updated_at: string;
  gate_passed_at: string | null;
  merged_at: string | null;
  missed_conflict: boolean;
  reverted: boolean;
  active_locks?: TicketLockSummary[];
}

export interface WorkerRunItem {
  id: number;
  ticket_id: number;
  stage: "triage" | "explore" | "plan" | "build" | "verify" | "review";
  provider: string;
  model: string;
  harness: string;
  sandbox_name: string | null;
  exit_code: number | null;
  input_tokens: number | null;
  output_tokens: number | null;
  total_tokens: number;
  patch_sha256: string | null;
  artifact_uri: string | null;
  started_at: string;
  finished_at: string | null;
  duration_seconds: number | null;
}

export interface AuditEventItem {
  id: number | null;
  ticket_id: number | null;
  actor: string;
  event_type: string;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface TicketDetailPayload {
  ticket: TicketItem;
  worker_runs: WorkerRunItem[];
  locks: TicketLockSummary[];
  children: TicketItem[];
  audit_events: AuditEventItem[];
}

export interface LockGraphLockRow {
  repo_id: number;
  ticket_id: number;
  ticket_title: string;
  ticket_state: string;
  dlt_id: string | null;
  pr_number: number | null;
  scope_kind: "entity_direct" | "entity_blast_radius" | "file_path";
  scope_key: string;
  operation: string;
  lock_state: "declared" | "held";
  updated_at: string;
}

export interface LockGraphNode {
  ticket_id: number;
  title: string;
  state: string;
  mode: string;
  dlt_id: string | null;
  pr_number: number | null;
  role: "blocker" | "waiting" | "holding" | "both";
}

export interface BlockingEdge {
  repo_id: number;
  blocked_ticket_id: number;
  blocking_ticket_id: number;
  scope_key: string;
  scope_kind: string;
  blocked_operation: string;
  blocking_operation: string;
}

export interface HotEntityRow {
  repo_id?: number;
  scope_key: string;
  scope_kind: string;
  held_count: number;
  waiting_count: number;
  total_count: number;
  ticket_ids: number[];
}

export interface LockGraphPayload {
  locks: LockGraphLockRow[];
  nodes: LockGraphNode[];
  blocking_edges: BlockingEdge[];
  hot_entities: HotEntityRow[];
  summary: {
    active_lock_count: number;
    held_count: number;
    waiting_count: number;
    blocking_edge_count: number;
  };
}

export interface WaveMemberTicket {
  ticket_id: number;
  title: string;
  state: string;
  dlt_id: string | null;
  pr_number: number | null;
  missed_conflict: boolean;
}

export interface WaveBatchItem {
  id: number;
  repo_id: number;
  repo_slug: string;
  wave_branch: string;
  state: WaveBatchState;
  ticket_ids: number[];
  tickets: WaveMemberTicket[];
  created_at: string;
  merged_at: string | null;
}

export interface WaveTriggerReceipt {
  workflow_id: string;
  repo_id: number;
  repo_slug: string;
  wave_prefix: string;
  max_batch_size: number;
  check_baseline: boolean;
}

export interface SanitizedConfigPayload {
  schema_version: string;
  name: string;
  worker_defaults: {
    harness: string | null;
    runner: string;
  };
  secret_env_names: string[];
  repositories: Array<{
    owner: string;
    name: string;
    slug: string;
    forge: string;
    token_env: string | null;
    webhook_secret_env: string | null;
    api_base_url: string | null;
  }>;
  network_policy: {
    allow_egress_hosts: string[];
  };
  x_eidos: {
    base_ref: string;
    strict_drift: boolean;
    fail_on_warnings: boolean;
    spec_approval: {
      label: string;
      command: string;
      status_context: string;
      hash_sections: string[];
    };
    protected_paths: string[];
    merge_policy: {
      mode: string;
      wave_batch_size: number;
      require_independent_review: boolean;
    };
    providers: Record<
      string,
      {
        api_key_env: string;
        max_concurrent_runs: number;
        backoff_max_retries: number;
      }
    >;
    runners: {
      default_timeout_seconds: number;
      max_turns_per_stage: number;
      prebaked_image: string;
    };
    temporal: {
      address: string;
      namespace: string;
      task_queue: string;
    };
    holdout?: {
      suite_dir: string;
      command: string[];
      timeout_seconds: number;
      image: string;
    } | null;
  };
  integrations: {
    github_enabled: boolean;
    gitlab_enabled: boolean;
    index_enabled: boolean;
  };
}

export interface BlastRadiusPreviewPayload {
  blast_radius: Record<string, unknown>;
  lock_collisions: Array<{
    ticket_id: number;
    scope_kind: string;
    scope_key: string;
    operation: string;
    lock_state: string;
  }>;
}

export type AgentRole = "triage" | "researcher" | "planner" | "builder" | "reviewer";
export type AllocationStage = "triage" | "research" | "plan" | "build" | "review";
export type McpTransport = "streamable_http" | "sse";
export type McpRiskLevel = "read_only" | "mutating" | "external";

export const STAGE_TO_AGENT_ROLE: Record<AllocationStage, AgentRole> = {
  triage: "triage",
  research: "researcher",
  plan: "planner",
  build: "builder",
  review: "reviewer",
};

export interface SetupStatusPayload {
  setup_completed: boolean;
  deployment_mode?: DeploymentMode;
  index_service_configured?: boolean;
  repo_count: number;
  provider_count: number;
  agent_count: number;
  allowed_secret_envs_restricted: boolean;
  max_concurrency_ceiling: number | null;
}

export interface AllowedSecretsPayload {
  restricted: boolean;
  allowed_env_names: string[];
  max_concurrency_ceiling: number | null;
}

export interface FactorySettingsRecord {
  factory_name: string;
  setup_completed: boolean;
  deployment_mode?: DeploymentMode;
  remote_index_config?: RemoteIndexConfig;
  base_ref: string;
  strict_drift: boolean;
  fail_on_warnings: boolean;
  spec_approval: {
    mode?: string;
    label?: string;
    command?: string;
    status_context?: string;
    hash_sections?: string[];
    allowed_approvers?: string[];
  };
  merge_policy: {
    mode?: string;
    wave_batch_size?: number;
    require_independent_review?: boolean;
  };
  protected_paths: string[];
  allowed_egress_hosts: string[];
  temporal_address: string;
  temporal_namespace: string;
  temporal_task_queue: string;
  updated_by: string | null;
  updated_at: string;
}

export interface ManagedRepoRecord {
  id: number;
  slug: string;
  forge: "github" | "gitlab" | "bare_git";
  default_branch: string;
  clone_url: string | null;
  token_env: string | null;
  webhook_secret_env: string | null;
  api_base_url: string | null;
  enabled: boolean;
  indexed_main_sha: string | null;
  index_enabled?: boolean;
  index_history_depth?: number | null;
  index_max_snapshots?: number | null;
  created_at: string;
}

export type RepoRecord = ManagedRepoRecord;

export interface RemoteIndexRepoItem extends ManagedRepoRecord {
  index_enabled: boolean;
  index_history_depth: number | null;
  index_max_snapshots: number | null;
  snapshot: RepoSnapshotStatus | null;
}

export interface RemoteIndexPayload {
  deployment_mode: DeploymentMode;
  index_service_configured: boolean;
  index_service_reachable: boolean;
  index_service_error: string | null;
  settings: RemoteIndexConfig;
  embeddings: RemoteIndexEmbeddingsStatus;
  model_dir: string | null;
  repos: RemoteIndexRepoItem[];
}

export interface ProviderRecord {
  name: string;
  api_key_env: string;
  max_concurrent_runs: number;
  backoff_max_retries: number;
  enabled: boolean;
  active_runs: number;
  utilization: number;
  updated_by: string | null;
  updated_at: string;
}

export interface HarnessRecord {
  name: string;
  image: string;
  default_timeout_seconds: number;
  max_turns_per_stage: number;
  enabled: boolean;
  updated_by: string | null;
  updated_at: string;
}

export interface McpServerRecord {
  id: number;
  slug: string;
  display_name: string;
  transport: McpTransport;
  url: string;
  allow_private_host: boolean;
  auth_header_name: string | null;
  auth_token_env: string | null;
  risk_level: McpRiskLevel;
  declared_tools: string[];
  version: number;
  enabled: boolean;
  created_at: string;
  updated_at: string;
}

export interface AgentMcpBinding {
  mcp_server_id: number;
  mcp_slug: string | null;
  risk_level: McpRiskLevel | null;
  allowed_tools: string[];
}

export interface AgentProfileRecord {
  id: number;
  slug: string;
  display_name: string;
  role: AgentRole;
  harness_name: string;
  provider_name: string | null;
  model: string | null;
  max_concurrent_runs: number;
  prompt_body: string;
  allowed_builtins: string[];
  allowed_tool_kinds: string[];
  mcps: AgentMcpBinding[];
  has_mutating_warning: boolean;
  active_runs: number;
  utilization: number;
  version: number;
  enabled: boolean;
  created_at: string;
  updated_at: string;
}

export interface RevisionRecord {
  id: number;
  entity_kind: "agent" | "mcp";
  entity_id: number;
  version: number;
  snapshot: Record<string, unknown>;
  change_summary: string;
  changed_by: string;
  created_at: string;
}

export interface AllocationRuleRecord {
  id: number;
  repo_id: number | null;
  mode: TicketMode | null;
  stage: AllocationStage;
  domain_tag: string | null;
  label_tag: string | null;
  priority: number;
  agent_profile_id: number;
  enabled: boolean;
  created_at: string;
  updated_at: string;
}

export interface AllocationPreviewMatch {
  rule: AllocationRuleRecord | null;
  agent: AgentProfileRecord | null;
}

export interface AllocationPreviewPayload {
  matches: Record<AllocationStage, AllocationPreviewMatch>;
}

export interface UtilizationPayload {
  max_concurrency_ceiling: number | null;
  providers: Array<{
    name: string;
    active_runs: number;
    max_concurrent_runs: number;
    utilization: number;
    enabled: boolean;
  }>;
  agents: Array<{
    id: number;
    slug: string;
    role: AgentRole;
    provider_name: string | null;
    harness_name: string;
    active_runs: number;
    max_concurrent_runs: number;
    utilization: number;
    enabled: boolean;
  }>;
}
