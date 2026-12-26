import { describe, expect, it, vi } from "vitest";
import { ConsoleApiError, createConsoleApiClient } from "../app/lib/api.server";

describe("ConsoleApiClient server BFF client", () => {
  it("attaches Bearer token and X-Factory-Actor on read and mutating endpoints", async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    const mockFetch: typeof fetch = vi.fn(async (input, init) => {
      calls.push({ url: String(input), init });
      return new Response(JSON.stringify({ approved: true, forge_status_posted: true, ticket: { id: 1 } }), {
        status: 202,
        headers: { "Content-Type": "application/json" },
      });
    });

    const client = createConsoleApiClient({
      baseUrl: "http://console-api:8082/",
      apiToken: "tok-123",
      actor: "alice-ops",
      fetchImpl: mockFetch,
    });

    const res = await client.approveSpec(1, { contract_hash: "a".repeat(64) });
    expect(res.approved).toBe(true);
    expect(calls).toHaveLength(1);
    expect(calls[0]?.url).toBe("http://console-api:8082/v1/tickets/1/approve-spec");
    const headers = calls[0]?.init?.headers as Record<string, string>;
    expect(headers.Authorization).toBe("Bearer tok-123");
    expect(headers["X-Factory-Actor"]).toBe("alice-ops");
  });

  it("fails closed when FACTORY_API_TOKEN is empty and surfaces HTTP errors", async () => {
    const noTokenClient = createConsoleApiClient({
      baseUrl: "http://console-api:8082",
      apiToken: "   ",
    });
    await expect(noTokenClient.getOverview()).rejects.toBeInstanceOf(ConsoleApiError);

    const errFetch: typeof fetch = vi.fn(async () => {
      return new Response(JSON.stringify({ error: "Circuit breaker open" }), { status: 503 });
    });
    const client = createConsoleApiClient({
      baseUrl: "http://console-api:8082",
      apiToken: "tok-123",
      fetchImpl: errFetch,
    });
    await expect(client.tripCircuitBreaker("test")).rejects.toMatchObject({
      status: 503,
      message: "Circuit breaker open",
    });

    const waveFetch: typeof fetch = vi.fn(async (input, init) => {
      expect(String(input)).toBe("http://console-api:8082/v1/waves/run");
      expect(init?.method).toBe("POST");
      return new Response(
        JSON.stringify({
          workflow_id: "wave-merge-1-abcd1234",
          repo_id: 1,
          repo_slug: "mchawa/eidos-factory",
          wave_prefix: "eidos/wave",
          max_batch_size: 15,
          check_baseline: true,
        }),
        { status: 202, headers: { "Content-Type": "application/json" } },
      );
    });
    const waveClient = createConsoleApiClient({
      baseUrl: "http://console-api:8082",
      apiToken: "tok-123",
      actor: "alice-ops",
      fetchImpl: waveFetch,
    });
    const receipt = await waveClient.triggerWaveMerge({ repo_id: 1 });
    expect(receipt.workflow_id).toBe("wave-merge-1-abcd1234");
  });

  it("sends target_version on agent and MCP rollback and preserves Delta 3 payloads", async () => {
    const calls: Array<{ url: string; method: string; body: Record<string, unknown> }> = [];
    const mockFetch: typeof fetch = vi.fn(async (input, init) => {
      calls.push({
        url: String(input),
        method: String(init?.method ?? "GET"),
        body: init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {},
      });
      return new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });

    const client = createConsoleApiClient({
      baseUrl: "http://console-api:8082",
      apiToken: "tok-123",
      actor: "alice-ops",
      fetchImpl: mockFetch,
    });

    await client.rollbackAgent(10, 2);
    await client.rollbackMcp(7, 1);
    await client.createMcp({
      slug: "docs",
      display_name: "Docs",
      transport: "streamable_http",
      url: "https://mcp.example.com/v1",
      allow_private_host: false,
      risk_level: "read_only",
      declared_tools: ["search_docs"],
      enabled: true,
      change_summary: "Initial add",
    });
    await client.updateAllocation(3, { priority: 25, enabled: false });
    await client.updateRepo(5, { api_base_url: "https://git.internal/api/v4" });
    await client.updateProvider("openai", { max_concurrent_runs: 12 });

    expect(calls[0]).toEqual({
      url: "http://console-api:8082/v1/agents/10/rollback",
      method: "POST",
      body: { target_version: 2 },
    });
    expect(calls[1]).toEqual({
      url: "http://console-api:8082/v1/mcps/7/rollback",
      method: "POST",
      body: { target_version: 1 },
    });
    expect(calls[2]?.body.change_summary).toBe("Initial add");
    expect(calls[3]).toEqual({
      url: "http://console-api:8082/v1/allocations/3",
      method: "PUT",
      body: { priority: 25, enabled: false },
    });
    expect(calls[4]?.body.api_base_url).toBe("https://git.internal/api/v4");
    expect(calls[5]).toEqual({
      url: "http://console-api:8082/v1/providers/openai",
      method: "PUT",
      body: { max_concurrent_runs: 12 },
    });
  });

  it("calls remote index status, settings, sync, rebuild, and index_only setup/repo endpoints", async () => {
    const calls: Array<{ url: string; method: string; body: Record<string, unknown> }> = [];
    const mockFetch: typeof fetch = vi.fn(async (input, init) => {
      calls.push({
        url: String(input),
        method: String(init?.method ?? "GET"),
        body: init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {},
      });
      return new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });

    const client = createConsoleApiClient({
      baseUrl: "http://console-api:8082",
      apiToken: "tok-123",
      actor: "index-admin",
      fetchImpl: mockFetch,
    });

    await client.getRemoteIndex();
    await client.updateRemoteIndexSettings({
      enable_embeddings: true,
      history_depth: 250,
      max_snapshots: 8,
      poll_interval_seconds: 60,
      public_url: "https://index.acme.internal",
      deployment_mode: "index_only",
    });
    await client.syncRemoteIndex();
    await client.rebuildRemoteIndexRepo(4, { branch: "main", wait: false });
    await client.completeSetup({
      factory_name: "Acme Index",
      deployment_mode: "index_only",
      repository: {
        slug: "acme/core",
        forge: "github",
        default_branch: "main",
        index_enabled: true,
        index_history_depth: 300,
        index_max_snapshots: 4,
      },
      remote_index_config: {
        enable_embeddings: false,
        public_url: "https://index.acme.internal",
        poll_interval_seconds: 0,
      },
    });
    await client.createRepo({
      slug: "acme/web",
      forge: "gitlab",
      default_branch: "main",
      index_enabled: true,
      index_history_depth: 120,
      index_max_snapshots: 3,
    });
    await client.updateRepo(4, {
      index_enabled: false,
      index_history_depth: null,
      index_max_snapshots: 2,
    });

    expect(calls[0]).toEqual({
      url: "http://console-api:8082/v1/remote-index",
      method: "GET",
      body: {},
    });
    expect(calls[1]).toEqual({
      url: "http://console-api:8082/v1/remote-index/settings",
      method: "PUT",
      body: {
        enable_embeddings: true,
        history_depth: 250,
        max_snapshots: 8,
        poll_interval_seconds: 60,
        public_url: "https://index.acme.internal",
        deployment_mode: "index_only",
      },
    });
    expect(calls[2]).toEqual({
      url: "http://console-api:8082/v1/remote-index/sync",
      method: "POST",
      body: {},
    });
    expect(calls[3]).toEqual({
      url: "http://console-api:8082/v1/remote-index/repos/4/rebuild",
      method: "POST",
      body: { branch: "main", wait: false },
    });
    expect(calls[4]).toEqual({
      url: "http://console-api:8082/v1/setup/complete",
      method: "POST",
      body: {
        factory_name: "Acme Index",
        deployment_mode: "index_only",
        repository: {
          slug: "acme/core",
          forge: "github",
          default_branch: "main",
          index_enabled: true,
          index_history_depth: 300,
          index_max_snapshots: 4,
        },
        remote_index_config: {
          enable_embeddings: false,
          public_url: "https://index.acme.internal",
          poll_interval_seconds: 0,
        },
      },
    });
    expect(calls[5]).toMatchObject({
      url: "http://console-api:8082/v1/repos",
      method: "POST",
      body: {
        slug: "acme/web",
        index_enabled: true,
        index_history_depth: 120,
        index_max_snapshots: 3,
      },
    });
    expect(calls[6]).toMatchObject({
      url: "http://console-api:8082/v1/repos/4",
      method: "PUT",
      body: {
        index_enabled: false,
        index_history_depth: null,
        index_max_snapshots: 2,
      },
    });
  });
});
