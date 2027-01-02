export type RepoForge = "github" | "gitlab" | "bare_git";

export type DiscoveryForge = "github" | "gitlab";

export type CredentialForge = "github" | "gitlab";

export type CredentialAuthKind = "pat" | "github_app";

export type RepoAuthMode = "none" | "pat" | "github_app" | "profile";

export interface ForgeCredentialRecord {
  id: number;
  name: string;
  forge: CredentialForge;
  auth_kind: CredentialAuthKind;
  api_base_url: string | null;
  token_env: string | null;
  github_app_id: number | null;
  github_app_installation_id: number | null;
  github_app_private_key_env: string | null;
  github_app_private_key_file: string | null;
  repos_count: number;
  discovery_sources_count: number;
  created_at: string;
  updated_at: string;
}

export interface CreateForgeCredentialInput {
  name: string;
  forge: CredentialForge;
  auth_kind: CredentialAuthKind;
  api_base_url?: string | null;
  token_env?: string | null;
  github_app_id?: number | null;
  github_app_installation_id?: number | null;
  github_app_private_key_env?: string | null;
  github_app_private_key_file?: string | null;
}

export interface UpdateForgeCredentialInput {
  name?: string;
  auth_kind?: CredentialAuthKind;
  api_base_url?: string | null;
  token_env?: string | null;
  github_app_id?: number | null;
  github_app_installation_id?: number | null;
  github_app_private_key_env?: string | null;
  github_app_private_key_file?: string | null;
}

export type IndexJobStatus = "queued" | "running" | "succeeded" | "failed" | "cancelled";

export type IndexJobTriggerSource = "webhook" | "poll" | "admin" | "bulk";

export type ApiTokenRole = "read" | "admin";

export type ApiTokenScopeMode = "all_repos" | "selected_repos";

export interface ServerSettingsRecord {
  enable_embeddings: boolean;
  default_history_depth: number;
  default_max_snapshots: number;
  default_poll_interval_seconds: number;
  public_api_url: string | null;
  default_rate_limit_rpm: number;
  presigned_redirect_enabled: boolean;
  presigned_ttl_seconds: number;
  portal_enabled?: boolean;
  updated_at: string;
}

export interface SnapshotRecord {
  id: number;
  repo_id: number;
  commit_sha: string;
  branch: string;
  schema_version: string;
  embedding_schema_version: string;
  uncompressed_sha256: string;
  uncompressed_bytes: number;
  zstd_object_key: string;
  zstd_sha256: string;
  zstd_bytes: number;
  gzip_object_key: string;
  gzip_sha256: string;
  gzip_bytes: number;
  has_embeddings: boolean;
  embedding_warning: string | null;
  has_portal?: boolean;
  portal_prefix?: string | null;
  portal_built_at?: string | null;
  portal_warning?: string | null;
  is_latest: boolean;
  built_at: string;
  build_duration_ms: number;
}

export interface RepoSnapshotHistoryItem {
  id: number;
  branch: string;
  commit_sha: string;
  is_latest: boolean;
  schema_version: string;
  embedding_schema_version: string;
  has_embeddings: boolean;
  built_at: string;
  has_portal: boolean;
  portal_built_at: string | null;
  portal_warning: string | null;
}

export interface RepoSnapshotsResponse {
  repo_id: number;
  default_branch: string;
  items: RepoSnapshotHistoryItem[];
  limit: number;
}

export interface IndexJobRecord {
  id: number;
  repo_id: number;
  repo_slug?: string | null;
  requested_sha: string | null;
  branch: string | null;
  trigger_source: IndexJobTriggerSource;
  status: IndexJobStatus;
  priority: number;
  attempts: number;
  max_attempts: number;
  run_after: string;
  worker_id: string | null;
  lease_expires_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  snapshot_id: number | null;
  error_message: string | null;
  created_at: string;
  updated_at: string;
}

export interface AdminRepoItem {
  id: number;
  forge: RepoForge;
  slug: string;
  default_branch: string;
  tracked_branches?: string[];
  clone_url: string | null;
  auth_mode?: RepoAuthMode;
  credential_profile_id?: number | null;
  credential_profile_name?: string | null;
  credential_profile_auth_kind?: CredentialAuthKind | null;
  token_env: string | null;
  webhook_secret_env: string | null;
  github_app_id?: number | null;
  github_app_installation_id?: number | null;
  github_app_private_key_env?: string | null;
  github_app_private_key_file?: string | null;
  enabled: boolean;
  index_enabled: boolean;
  portal_enabled?: boolean | null;
  history_depth: number | null;
  max_snapshots: number | null;
  poll_interval_seconds: number | null;
  last_polled_at: string | null;
  last_remote_sha: string | null;
  poll_failure_count: number;
  next_poll_at: string | null;
  discovery_source_id?: number | null;
  created_at: string;
  updated_at: string;
  latest_snapshot?: SnapshotRecord | null;
  branch_snapshots?: SnapshotRecord[];
  snapshots?: SnapshotRecord[];
  snapshot_count?: number;
  active_job?: IndexJobRecord | null;
  active_jobs?: IndexJobRecord[];
}

export interface ApiTokenRecord {
  id: number;
  name: string;
  token_prefix: string;
  role: ApiTokenRole;
  scope_mode: ApiTokenScopeMode;
  repo_ids: number[];
  rate_limit_rpm: number | null;
  expires_at: string | null;
  revoked_at: string | null;
  last_used_at: string | null;
  created_by: string;
  created_at: string;
}

export interface AuditEventRecord {
  id: number;
  actor: string;
  action: string;
  target_type: string;
  target_id: string | null;
  details: Record<string, unknown>;
  created_at: string;
}

export interface StorageHealthSummary {
  backend: "s3" | "filesystem";
  healthy: boolean;
  bucket?: string | null;
  endpoint?: string | null;
  error?: string | null;
}

export interface EmbedServiceHealthSummary {
  enabled: boolean;
  configured: boolean;
  healthy: boolean;
  ready: boolean;
  workers_ready?: number;
  workers_total?: number;
  model_id?: string | null;
  embedding_dim?: number | null;
  error?: string | null;
}

export interface DatabaseHealthSummary {
  healthy: boolean;
  error?: string | null;
}

export interface AdminOverviewPayload {
  repos_total: number;
  repos_enabled: number;
  repos_indexed: number;
  snapshots_total: number;
  jobs_queued: number;
  jobs_running: number;
  jobs_succeeded?: number;
  jobs_failed: number;
  jobs_cancelled?: number;
  tokens_active: number;
  storage: StorageHealthSummary;
  embed_service: EmbedServiceHealthSummary;
  database?: DatabaseHealthSummary;
  settings?: ServerSettingsRecord;
}

export interface PaginatedResponse<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

export interface RepoCreateInput {
  forge: RepoForge;
  slug: string;
  default_branch?: string;
  tracked_branches?: string[];
  clone_url?: string | null;
  credential_profile_id?: number | null;
  token_env?: string | null;
  webhook_secret_env?: string | null;
  github_app_id?: number | null;
  github_app_installation_id?: number | null;
  github_app_private_key_env?: string | null;
  github_app_private_key_file?: string | null;
  enabled?: boolean;
  index_enabled?: boolean;
  portal_enabled?: boolean | null;
  history_depth?: number | null;
  max_snapshots?: number | null;
  poll_interval_seconds?: number | null;
  trigger_rebuild?: boolean;
}

export interface RepoUpdateInput {
  forge?: RepoForge;
  default_branch?: string;
  tracked_branches?: string[];
  clone_url?: string | null;
  credential_profile_id?: number | null;
  token_env?: string | null;
  webhook_secret_env?: string | null;
  github_app_id?: number | null;
  github_app_installation_id?: number | null;
  github_app_private_key_env?: string | null;
  github_app_private_key_file?: string | null;
  enabled?: boolean;
  index_enabled?: boolean;
  portal_enabled?: boolean | null;
  history_depth?: number | null;
  max_snapshots?: number | null;
  poll_interval_seconds?: number | null;
}

export interface BulkReposInput {
  repos: RepoCreateInput[];
  trigger_rebuild?: boolean;
}

export interface BulkImportItemError {
  index?: number;
  slug?: string | null;
  error: string;
}

export interface BulkReposResult {
  created: number;
  updated: number;
  jobs_enqueued?: number;
  items?: AdminRepoItem[];
  errors?: BulkImportItemError[];
}

export interface RebuildRepoInput {
  sha?: string | null;
  branch?: string | null;
  priority?: number;
}

export interface RebuildRepoResult {
  job: IndexJobRecord;
}

export interface PortalTicketResult {
  ticket: string;
  repo_id: number;
  branch?: string;
  commit_sha: string;
  portal_prefix: string;
  portal_built_at?: string | null;
  expires_at: string;
  portal_path: string;
}

export interface CreateTokenInput {
  name: string;
  role: ApiTokenRole;
  scope_mode: ApiTokenScopeMode;
  repo_ids?: number[];
  rate_limit_rpm?: number | null;
  expires_at?: string | null;
}

export interface CreateTokenResult {
  token: ApiTokenRecord;
  plaintext_token: string;
}

export interface UpdateSettingsInput {
  enable_embeddings?: boolean;
  default_history_depth?: number;
  default_max_snapshots?: number;
  default_poll_interval_seconds?: number;
  public_api_url?: string | null;
  default_rate_limit_rpm?: number;
  presigned_redirect_enabled?: boolean;
  presigned_ttl_seconds?: number;
  portal_enabled?: boolean;
}

export interface DiscoverySourceRecord {
  id: number;
  forge: DiscoveryForge;
  org_or_group: string;
  api_base_url: string | null;
  auth_mode?: "none" | "pat" | "profile";
  credential_profile_id?: number | null;
  credential_profile_name?: string | null;
  credential_profile_auth_kind?: CredentialAuthKind | null;
  token_env: string | null;
  webhook_token_env?: string | null;
  webhook_secret_env: string | null;
  require_eidos_dir: boolean;
  topic_filter: string[];
  include_regex: string | null;
  exclude_regex: string | null;
  default_index_enabled: boolean;
  auto_provision_webhook: boolean;
  sync_interval_seconds: number;
  enabled: boolean;
  last_synced_at: string | null;
  last_error: string | null;
  last_discovered_count: number;
  last_registered_count: number;
  last_disabled_count: number;
  sync_requested_at: string | null;
  next_sync_at: string | null;
  sync_failure_count: number;
  created_at: string;
  updated_at: string;
}

export interface CreateDiscoverySourceInput {
  forge: DiscoveryForge;
  org_or_group: string;
  api_base_url?: string | null;
  credential_profile_id?: number | null;
  token_env?: string | null;
  webhook_token_env?: string | null;
  webhook_secret_env?: string | null;
  require_eidos_dir?: boolean;
  topic_filter?: string[];
  include_regex?: string | null;
  exclude_regex?: string | null;
  default_index_enabled?: boolean;
  auto_provision_webhook?: boolean;
  sync_interval_seconds?: number;
  enabled?: boolean;
}

export interface UpdateDiscoverySourceInput {
  api_base_url?: string | null;
  credential_profile_id?: number | null;
  token_env?: string | null;
  webhook_token_env?: string | null;
  webhook_secret_env?: string | null;
  require_eidos_dir?: boolean;
  topic_filter?: string[];
  include_regex?: string | null;
  exclude_regex?: string | null;
  default_index_enabled?: boolean;
  auto_provision_webhook?: boolean;
  sync_interval_seconds?: number;
  enabled?: boolean;
}

export interface TriggerDiscoverySyncResult {
  status: string;
  discovery_source: DiscoverySourceRecord;
}
