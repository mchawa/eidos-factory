import { resolveApiIndexUrl } from "~/config/env.server";
import { redirectToLoginClearingSession, sanitizeActor } from "./session.server";
import {
  hasControlChars,
  parseIntStrict,
  stripAsciiSpaces,
  validateBranchName,
  validateSnapshotSha,
} from "./validation";
import type {
  AdminOverviewPayload,
  AdminRepoItem,
  ApiTokenRecord,
  AuditEventRecord,
  BulkImportItemError,
  BulkReposInput,
  BulkReposResult,
  CreateDiscoverySourceInput,
  CreateForgeCredentialInput,
  CreateTokenInput,
  CreateTokenResult,
  DiscoverySourceRecord,
  ForgeCredentialRecord,
  IndexJobRecord,
  PaginatedResponse,
  PortalTicketResult,
  RebuildRepoInput,
  RebuildRepoResult,
  RepoCreateInput,
  RepoSnapshotsResponse,
  RepoUpdateInput,
  ServerSettingsRecord,
  TriggerDiscoverySyncResult,
  UpdateDiscoverySourceInput,
  UpdateForgeCredentialInput,
  UpdateSettingsInput,
} from "./types";

const DEFAULT_TIMEOUT_MS = 15_000;

export class ApiIndexError extends Error {
  readonly status: number;
  readonly details?: unknown;
  readonly errors?: BulkImportItemError[];

  constructor(message: string, status: number, details?: unknown) {
    super(message);
    this.name = "ApiIndexError";
    this.status = status;
    this.details = details;
    if (
      details &&
      typeof details === "object" &&
      Array.isArray((details as Record<string, unknown>).errors)
    ) {
      const parsedErrors: BulkImportItemError[] = [];
      for (const rawItem of (details as Record<string, unknown>).errors as unknown[]) {
        if (
          rawItem &&
          typeof rawItem === "object" &&
          typeof (rawItem as Record<string, unknown>).error === "string"
        ) {
          const rec = rawItem as Record<string, unknown>;
          parsedErrors.push({
            ...(typeof rec.index === "number" ? { index: rec.index } : {}),
            ...(typeof rec.slug === "string" ? { slug: rec.slug } : { slug: null }),
            error: rec.error as string,
          });
        }
      }
      if (parsedErrors.length > 0) {
        this.errors = parsedErrors;
      }
    }
  }
}

export interface ApiIndexClientOptions {
  baseUrl?: string;
  apiToken: string;
  actor?: string;
  fetchImpl?: typeof fetch;
  timeoutMs?: number;
}

/**
 * Direct server-side HTTP client for `apps/api-index` `/v1/admin/*` endpoints.
 * Always runs strictly server-side using the decrypted session bearer token.
 */
export class ApiIndexClient {
  private readonly baseUrl: string;
  private readonly apiToken: string;
  private readonly actor: string;
  private readonly fetchImpl: typeof fetch;
  private readonly timeoutMs: number;

  constructor(options: ApiIndexClientOptions) {
    this.baseUrl = resolveApiIndexUrl(options.baseUrl);
    this.apiToken = (options.apiToken ?? "").trim();
    this.actor = sanitizeActor(options.actor);
    this.fetchImpl = options.fetchImpl ?? fetch;
    this.timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;
  }

  private buildHeaders(extra: Record<string, string> = {}): Record<string, string> {
    if (!this.apiToken) {
      throw new ApiIndexError("Admin API token is missing.", 401);
    }
    if (/[^\x21-\x7e]/.test(this.apiToken)) {
      throw new ApiIndexError(
        "Invalid API token format: tokens must contain printable ASCII characters only.",
        401,
      );
    }
    return {
      Authorization: `Bearer ${this.apiToken}`,
      "X-Eidos-Actor": this.actor,
      ...extra,
    };
  }

  private async requestJson<T>(path: string, init: RequestInit = {}): Promise<T> {
    const headers = this.buildHeaders({
      ...(init.body ? { "Content-Type": "application/json" } : {}),
      ...(init.headers as Record<string, string> | undefined),
    });
    const signal =
      init.signal ??
      (this.timeoutMs > 0 && typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout === "function"
        ? AbortSignal.timeout(this.timeoutMs)
        : undefined);
    let response: Response;
    let text = "";
    try {
      response = await this.fetchImpl(`${this.baseUrl}${path}`, {
        ...init,
        signal,
        headers,
      });
      if (response.status === 204) {
        return {} as T;
      }
      text = await response.text();
    } catch (err) {
      const detail = err instanceof Error ? err.message : "upstream unreachable";
      throw new ApiIndexError(`API Index server unreachable: ${detail}`, 503);
    }

    let parsed: Record<string, unknown> = {};
    if (text) {
      try {
        parsed = JSON.parse(text) as Record<string, unknown>;
      } catch {
        parsed = { error: text.slice(0, 240) };
      }
    }

    if (!response.ok) {
      const errMsg =
        typeof parsed.error === "string"
          ? parsed.error
          : typeof parsed.detail === "string"
            ? parsed.detail
            : `API Index error (${response.status})`;
      throw new ApiIndexError(errMsg, response.status, parsed);
    }
    return parsed as T;
  }

  getOverview(): Promise<AdminOverviewPayload> {
    return this.requestJson<AdminOverviewPayload>("/v1/admin/overview");
  }

  async listRepos(
    params: {
      q?: string;
      forge?: string;
      enabled?: boolean;
      limit?: number;
      offset?: number;
    } = {},
  ): Promise<PaginatedResponse<AdminRepoItem>> {
    const qs = new URLSearchParams();
    if (params.q) qs.set("q", params.q);
    if (params.forge) qs.set("forge", params.forge);
    if (params.enabled !== undefined) qs.set("enabled", String(params.enabled));
    if (params.limit !== undefined) qs.set("limit", String(params.limit));
    if (params.offset !== undefined) qs.set("offset", String(params.offset));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    const data = await this.requestJson<{
      items?: AdminRepoItem[];
      total?: number;
      limit?: number;
      offset?: number;
    }>(`/v1/admin/repos${suffix}`);
    const items = Array.isArray(data.items) ? data.items : [];
    return {
      items,
      total: typeof data.total === "number" ? data.total : items.length,
      limit: typeof data.limit === "number" ? data.limit : (params.limit ?? items.length),
      offset: typeof data.offset === "number" ? data.offset : (params.offset ?? 0),
    };
  }

  getRepo(repoId: number): Promise<AdminRepoItem> {
    return this.requestJson<AdminRepoItem>(`/v1/admin/repos/${repoId}`);
  }

  async createRepo(input: RepoCreateInput): Promise<AdminRepoItem> {
    const res = await this.requestJson<AdminRepoItem | { repo: AdminRepoItem }>("/v1/admin/repos", {
      method: "POST",
      body: JSON.stringify(input),
    });
    return "repo" in res && res.repo ? res.repo : (res as AdminRepoItem);
  }

  bulkUpsertRepos(input: BulkReposInput): Promise<BulkReposResult> {
    return this.requestJson<BulkReposResult>("/v1/admin/repos/bulk", {
      method: "POST",
      body: JSON.stringify(input),
    });
  }

  async updateRepo(repoId: number, input: RepoUpdateInput): Promise<AdminRepoItem> {
    const res = await this.requestJson<AdminRepoItem | { repo: AdminRepoItem }>(
      `/v1/admin/repos/${repoId}`,
      {
        method: "PATCH",
        body: JSON.stringify(input),
      },
    );
    return "repo" in res && res.repo ? res.repo : (res as AdminRepoItem);
  }

  async deleteRepo(repoId: number): Promise<{ deleted: boolean; repo_id: number }> {
    const res = await this.requestJson<{ deleted?: boolean; repo_id?: number }>(
      `/v1/admin/repos/${repoId}`,
      { method: "DELETE" },
    );
    return {
      deleted: res.deleted ?? true,
      repo_id: res.repo_id ?? repoId,
    };
  }

  async rebuildRepo(repoId: number, input: RebuildRepoInput = {}): Promise<RebuildRepoResult> {
    const res = await this.requestJson<RebuildRepoResult | IndexJobRecord>(
      `/v1/admin/repos/${repoId}/rebuild`,
      {
        method: "POST",
        body: JSON.stringify(input),
      },
    );
    if ("job" in res && res.job) {
      return res;
    }
    return { job: res as IndexJobRecord };
  }

  createPortalTicket(
    repoId: number,
    input: { sha?: string | null; branch?: string | null } = {},
  ): Promise<PortalTicketResult> {
    const safeRepoId = parseIntStrict(repoId, { min: 1 });
    if (safeRepoId === null) {
      throw new ApiIndexError("Invalid repository ID.", 400);
    }
    const body: { sha?: string; branch?: string } = {};
    if (typeof input.branch === "string") {
      if (hasControlChars(input.branch)) {
        throw new ApiIndexError("Branch name contains disallowed Git ref characters.", 400);
      }
      const strippedBranch = stripAsciiSpaces(input.branch);
      if (strippedBranch) {
        const branchRes = validateBranchName(strippedBranch);
        if (!branchRes.ok) {
          throw new ApiIndexError(branchRes.error, 400);
        }
        body.branch = branchRes.value;
      }
    }
    if (typeof input.sha === "string") {
      const shaRes = validateSnapshotSha(input.sha);
      if (!shaRes.ok) {
        throw new ApiIndexError(shaRes.error, 400);
      }
      if (shaRes.value) {
        body.sha = shaRes.value;
      }
    }
    return this.requestJson<PortalTicketResult>(`/v1/repos/${safeRepoId}/portal/ticket`, {
      method: "POST",
      body: JSON.stringify(body),
    });
  }

  listRepoSnapshots(
    repoId: number,
    params: {
      branch?: string;
      has_portal?: boolean;
      limit?: number;
    } = {},
  ): Promise<RepoSnapshotsResponse> {
    const safeRepoId = parseIntStrict(repoId, { min: 1 });
    if (safeRepoId === null) {
      throw new ApiIndexError("Invalid repository ID.", 400);
    }
    const qs = new URLSearchParams();
    if (typeof params.branch === "string") {
      if (hasControlChars(params.branch)) {
        throw new ApiIndexError("Branch name contains disallowed Git ref characters.", 400);
      }
      const strippedBranch = stripAsciiSpaces(params.branch);
      if (strippedBranch) {
        const branchRes = validateBranchName(strippedBranch);
        if (!branchRes.ok) {
          throw new ApiIndexError(branchRes.error, 400);
        }
        qs.set("branch", branchRes.value);
      }
    }
    if (params.has_portal !== undefined) {
      qs.set("has_portal", String(params.has_portal));
    }
    if (params.limit !== undefined) {
      const safeLimit = parseIntStrict(params.limit, { min: 1, max: 100 });
      if (safeLimit === null) {
        throw new ApiIndexError("'limit' must be an integer between 1 and 100.", 400);
      }
      qs.set("limit", String(safeLimit));
    }
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return this.requestJson<RepoSnapshotsResponse>(`/v1/repos/${safeRepoId}/snapshots${suffix}`);
  }

  async listJobs(
    params: {
      status?: string;
      repoId?: number;
      limit?: number;
      offset?: number;
    } = {},
  ): Promise<PaginatedResponse<IndexJobRecord>> {
    const qs = new URLSearchParams();
    if (params.status) qs.set("status", params.status);
    if (params.repoId !== undefined) qs.set("repo_id", String(params.repoId));
    if (params.limit !== undefined) qs.set("limit", String(params.limit));
    if (params.offset !== undefined) qs.set("offset", String(params.offset));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    const data = await this.requestJson<{
      items?: IndexJobRecord[];
      total?: number;
      limit?: number;
      offset?: number;
    }>(`/v1/admin/jobs${suffix}`);
    const items = Array.isArray(data.items) ? data.items : [];
    return {
      items,
      total: typeof data.total === "number" ? data.total : items.length,
      limit: typeof data.limit === "number" ? data.limit : (params.limit ?? items.length),
      offset: typeof data.offset === "number" ? data.offset : (params.offset ?? 0),
    };
  }

  getJob(jobId: number): Promise<IndexJobRecord> {
    return this.requestJson<IndexJobRecord>(`/v1/admin/jobs/${jobId}`);
  }

  async retryJob(jobId: number): Promise<IndexJobRecord> {
    const res = await this.requestJson<IndexJobRecord | { job: IndexJobRecord }>(
      `/v1/admin/jobs/${jobId}/retry`,
      { method: "POST", body: JSON.stringify({}) },
    );
    return "job" in res && res.job ? res.job : (res as IndexJobRecord);
  }

  async cancelJob(jobId: number): Promise<IndexJobRecord> {
    const res = await this.requestJson<IndexJobRecord | { job: IndexJobRecord }>(
      `/v1/admin/jobs/${jobId}/cancel`,
      { method: "POST", body: JSON.stringify({}) },
    );
    return "job" in res && res.job ? res.job : (res as IndexJobRecord);
  }

  async listTokens(
    params: {
      includeRevoked?: boolean;
      limit?: number;
      offset?: number;
    } = {},
  ): Promise<PaginatedResponse<ApiTokenRecord>> {
    const qs = new URLSearchParams();
    if (params.includeRevoked !== undefined) {
      qs.set("include_revoked", String(params.includeRevoked));
    }
    if (params.limit !== undefined) qs.set("limit", String(params.limit));
    if (params.offset !== undefined) qs.set("offset", String(params.offset));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    const data = await this.requestJson<{
      items?: ApiTokenRecord[];
      total?: number;
      limit?: number;
      offset?: number;
    }>(`/v1/admin/tokens${suffix}`);
    const items = Array.isArray(data.items) ? data.items : [];
    return {
      items,
      total: typeof data.total === "number" ? data.total : items.length,
      limit: typeof data.limit === "number" ? data.limit : (params.limit ?? items.length),
      offset: typeof data.offset === "number" ? data.offset : (params.offset ?? 0),
    };
  }

  async createToken(input: CreateTokenInput): Promise<CreateTokenResult> {
    const res = await this.requestJson<
      CreateTokenResult | (ApiTokenRecord & { plaintext_token: string })
    >("/v1/admin/tokens", {
      method: "POST",
      body: JSON.stringify(input),
    });
    if ("token" in res && res.token && typeof res.plaintext_token === "string") {
      return res;
    }
    const flat = res as ApiTokenRecord & { plaintext_token: string };
    const { plaintext_token, ...tokenRecord } = flat;
    return { token: tokenRecord, plaintext_token };
  }

  async revokeToken(tokenId: number): Promise<{ revoked: boolean; token_id: number }> {
    const res = await this.requestJson<{ revoked?: boolean; token_id?: number }>(
      `/v1/admin/tokens/${tokenId}`,
      { method: "DELETE" },
    );
    return {
      revoked: res.revoked ?? true,
      token_id: res.token_id ?? tokenId,
    };
  }

  getSettings(): Promise<ServerSettingsRecord> {
    return this.requestJson<ServerSettingsRecord>("/v1/admin/settings");
  }

  updateSettings(input: UpdateSettingsInput): Promise<ServerSettingsRecord> {
    return this.requestJson<ServerSettingsRecord>("/v1/admin/settings", {
      method: "PUT",
      body: JSON.stringify(input),
    });
  }

  async listAuditEvents(
    params: {
      actor?: string;
      action?: string;
      targetType?: string;
      limit?: number;
      offset?: number;
    } = {},
  ): Promise<PaginatedResponse<AuditEventRecord>> {
    const qs = new URLSearchParams();
    if (params.actor) qs.set("actor", params.actor);
    if (params.action) qs.set("action", params.action);
    if (params.targetType) qs.set("target_type", params.targetType);
    if (params.limit !== undefined) qs.set("limit", String(params.limit));
    if (params.offset !== undefined) qs.set("offset", String(params.offset));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    const data = await this.requestJson<{
      items?: AuditEventRecord[];
      total?: number;
      limit?: number;
      offset?: number;
    }>(`/v1/admin/audit${suffix}`);
    const items = Array.isArray(data.items) ? data.items : [];
    return {
      items,
      total: typeof data.total === "number" ? data.total : items.length,
      limit: typeof data.limit === "number" ? data.limit : (params.limit ?? items.length),
      offset: typeof data.offset === "number" ? data.offset : (params.offset ?? 0),
    };
  }

  async listDiscoverySources(
    params: {
      forge?: string;
      enabled?: boolean;
      limit?: number;
      offset?: number;
    } = {},
  ): Promise<PaginatedResponse<DiscoverySourceRecord>> {
    const qs = new URLSearchParams();
    if (params.forge) qs.set("forge", params.forge);
    if (params.enabled !== undefined) qs.set("enabled", String(params.enabled));
    if (params.limit !== undefined) qs.set("limit", String(params.limit));
    if (params.offset !== undefined) qs.set("offset", String(params.offset));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    const data = await this.requestJson<{
      items?: DiscoverySourceRecord[];
      total?: number;
      limit?: number;
      offset?: number;
    }>(`/v1/admin/discovery-sources${suffix}`);
    const items = Array.isArray(data.items) ? data.items : [];
    return {
      items,
      total: typeof data.total === "number" ? data.total : items.length,
      limit: typeof data.limit === "number" ? data.limit : (params.limit ?? items.length),
      offset: typeof data.offset === "number" ? data.offset : (params.offset ?? 0),
    };
  }

  createDiscoverySource(input: CreateDiscoverySourceInput): Promise<DiscoverySourceRecord> {
    return this.requestJson<DiscoverySourceRecord>("/v1/admin/discovery-sources", {
      method: "POST",
      body: JSON.stringify(input),
    });
  }

  updateDiscoverySource(
    sourceId: number,
    input: UpdateDiscoverySourceInput,
  ): Promise<DiscoverySourceRecord> {
    return this.requestJson<DiscoverySourceRecord>(`/v1/admin/discovery-sources/${sourceId}`, {
      method: "PATCH",
      body: JSON.stringify(input),
    });
  }

  async deleteDiscoverySource(
    sourceId: number,
  ): Promise<{ deleted: boolean; discovery_source_id: number }> {
    const res = await this.requestJson<{ deleted?: boolean; discovery_source_id?: number }>(
      `/v1/admin/discovery-sources/${sourceId}`,
      { method: "DELETE" },
    );
    return {
      deleted: res.deleted ?? true,
      discovery_source_id: res.discovery_source_id ?? sourceId,
    };
  }

  async listCredentials(
    params: {
      forge?: string;
      authKind?: string;
      limit?: number;
      offset?: number;
    } = {},
  ): Promise<PaginatedResponse<ForgeCredentialRecord>> {
    const qs = new URLSearchParams();
    if (params.forge) qs.set("forge", params.forge);
    if (params.authKind) qs.set("auth_kind", params.authKind);
    if (params.limit !== undefined) qs.set("limit", String(params.limit));
    if (params.offset !== undefined) qs.set("offset", String(params.offset));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    const data = await this.requestJson<{
      items?: ForgeCredentialRecord[];
      total?: number;
      limit?: number;
      offset?: number;
    }>(`/v1/admin/credentials${suffix}`);
    const items = Array.isArray(data.items) ? data.items : [];
    return {
      items,
      total: typeof data.total === "number" ? data.total : items.length,
      limit: typeof data.limit === "number" ? data.limit : (params.limit ?? items.length),
      offset: typeof data.offset === "number" ? data.offset : (params.offset ?? 0),
    };
  }

  getCredential(credentialId: number): Promise<ForgeCredentialRecord> {
    return this.requestJson<ForgeCredentialRecord>(`/v1/admin/credentials/${credentialId}`);
  }

  createCredential(input: CreateForgeCredentialInput): Promise<ForgeCredentialRecord> {
    return this.requestJson<ForgeCredentialRecord>("/v1/admin/credentials", {
      method: "POST",
      body: JSON.stringify(input),
    });
  }

  updateCredential(
    credentialId: number,
    input: UpdateForgeCredentialInput,
  ): Promise<ForgeCredentialRecord> {
    return this.requestJson<ForgeCredentialRecord>(`/v1/admin/credentials/${credentialId}`, {
      method: "PATCH",
      body: JSON.stringify(input),
    });
  }

  async deleteCredential(
    credentialId: number,
  ): Promise<{ deleted: boolean; credential_id: number }> {
    const res = await this.requestJson<{ deleted?: boolean; credential_id?: number }>(
      `/v1/admin/credentials/${credentialId}`,
      { method: "DELETE" },
    );
    return {
      deleted: res.deleted ?? true,
      credential_id: res.credential_id ?? credentialId,
    };
  }

  triggerDiscoverySourceSync(sourceId: number): Promise<TriggerDiscoverySyncResult> {
    return this.requestJson<TriggerDiscoverySyncResult>(
      `/v1/admin/discovery-sources/${sourceId}/sync`,
      { method: "POST", body: JSON.stringify({}) },
    );
  }
}

export function createApiIndexClient(options: ApiIndexClientOptions): ApiIndexClient {
  return new ApiIndexClient(options);
}

/**
 * Whenever upstream `/v1/admin/*` returns HTTP 401 or 403 (e.g. token revoked, expired, or rotated),
 * clear the operator session cookie with Expires=epoch and redirect to `/login`.
 */
export function rethrowIfAuthError(
  err: unknown,
  request: Request,
  env: NodeJS.ProcessEnv = process.env,
  nextPathOverride?: string,
): void {
  if (err instanceof Response) {
    throw err;
  }
  if (err instanceof ApiIndexError && (err.status === 401 || err.status === 403)) {
    throw redirectToLoginClearingSession(request, env, nextPathOverride);
  }
}
