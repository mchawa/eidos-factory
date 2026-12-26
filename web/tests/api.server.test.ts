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
  });
});
