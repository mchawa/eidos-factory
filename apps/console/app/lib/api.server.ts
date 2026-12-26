import type {
  AuditEventItem,
  BlastRadiusPreviewPayload,
  CircuitBreakerSnapshot,
  LockGraphPayload,
  OverviewPayload,
  ReadinessPayload,
  SanitizedConfigPayload,
  TicketDetailPayload,
  TicketItem,
  TicketMode,
  WaveBatchItem,
  WaveTriggerReceipt,
} from "./types";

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
    provider: string;
    model: string;
    priority: number;
    file_paths: string[];
  }): Promise<{ ticket: TicketItem; workflow_id: string }> {
    return this.requestJson("/v1/tickets", {
      method: "POST",
      body: JSON.stringify(input),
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
}

export function createConsoleApiClient(options: ConsoleApiClientOptions = {}): ConsoleApiClient {
  return new ConsoleApiClient(options);
}
