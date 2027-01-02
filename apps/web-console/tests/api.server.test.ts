import { describe, expect, it, vi } from "vitest";

import { ApiIndexError, createApiIndexClient } from "../app/lib/api.server";

describe("ApiIndexClient direct /v1/admin/* server client", () => {
  it("attaches Bearer token and X-Eidos-Actor across admin endpoints", async () => {
    const calls: Array<{ url: string; method: string; headers: Record<string, string>; body: unknown }> = [];
    const mockFetch: typeof fetch = vi.fn(async (input, init) => {
      calls.push({
        url: String(input),
        method: String(init?.method ?? "GET"),
        headers: (init?.headers ?? {}) as Record<string, string>,
        body: init?.body ? JSON.parse(String(init.body)) : null,
      });
      if (String(input).endsWith("/v1/admin/tokens") && init?.method === "POST") {
        return Response.json({
          id: 5,
          name: "ci",
          token_prefix: "eidos_rk_abc",
          role: "read",
          scope_mode: "all_repos",
          repo_ids: [],
          rate_limit_rpm: null,
          expires_at: null,
          revoked_at: null,
          last_used_at: null,
          created_by: "ops",
          created_at: "2026-12-30T00:00:00Z",
          plaintext_token: "eidos_rk_abc_full",
        });
      }
      if (init?.method === "DELETE") {
        return new Response(null, { status: 204 });
      }
      return Response.json({ items: [], total: 0 });
    });

    const client = createApiIndexClient({
      baseUrl: "http://api-index:8081/",
      apiToken: "eidos_ak_test_token",
      actor: "alice@ops",
      fetchImpl: mockFetch,
    });

    await client.getOverview();
    await client.listRepos({ q: "pay", forge: "github", enabled: true, limit: 25, offset: 50 });
    await client.bulkUpsertRepos({
      repos: [{ slug: "acme/pay", forge: "github" }],
      trigger_rebuild: true,
    });
    const delRes = await client.deleteRepo(9);
    expect(delRes).toEqual({ deleted: true, repo_id: 9 });

    const createdTok = await client.createToken({
      name: "ci",
      role: "read",
      scope_mode: "all_repos",
    });
    expect(createdTok.plaintext_token).toBe("eidos_rk_abc_full");
    expect(createdTok.token.id).toBe(5);

    expect(calls[0]?.url).toBe("http://api-index:8081/v1/admin/overview");
    expect(calls[0]?.headers.Authorization).toBe("Bearer eidos_ak_test_token");
    expect(calls[0]?.headers["X-Eidos-Actor"]).toBe("alice@ops");
    expect(calls[1]?.url).toBe(
      "http://api-index:8081/v1/admin/repos?q=pay&forge=github&enabled=true&limit=25&offset=50",
    );
    expect(calls[2]?.url).toBe("http://api-index:8081/v1/admin/repos/bulk");
    expect(calls[2]?.method).toBe("POST");
  });

  it("fails closed on empty token and surfaces HTTP and network errors as ApiIndexError", async () => {
    const emptyClient = createApiIndexClient({
      baseUrl: "http://api-index:8081",
      apiToken: "   ",
    });
    await expect(emptyClient.getOverview()).rejects.toMatchObject({ status: 401 });

    const errClient = createApiIndexClient({
      baseUrl: "http://api-index:8081",
      apiToken: "tok",
      fetchImpl: vi.fn(async () =>
        Response.json({ error: "Admin role required" }, { status: 403 }),
      ),
    });
    await expect(errClient.getOverview()).rejects.toMatchObject({
      status: 403,
      message: "Admin role required",
    });

    const netErrClient = createApiIndexClient({
      baseUrl: "http://api-index:8081",
      apiToken: "tok",
      fetchImpl: vi.fn(async () => {
        throw new Error("ECONNREFUSED");
      }),
    });
    await expect(netErrClient.getSettings()).rejects.toBeInstanceOf(ApiIndexError);
  });

  it("calls /v1/admin/credentials CRUD endpoints with filters and JSON payloads", async () => {
    const calls: Array<{ url: string; method: string; body: unknown }> = [];
    const mockFetch: typeof fetch = vi.fn(async (input, init) => {
      calls.push({
        url: String(input),
        method: String(init?.method ?? "GET"),
        body: init?.body ? JSON.parse(String(init.body)) : null,
      });
      if (init?.method === "GET" && String(input).includes("/v1/admin/credentials?")) {
        return Response.json({ items: [], total: 0, limit: 50, offset: 0 });
      }
      if (init?.method === "DELETE") {
        return Response.json({ deleted: true, credential_id: 4 });
      }
      return Response.json({
        id: 4,
        name: "gh-app-main",
        forge: "github",
        auth_kind: "github_app",
        api_base_url: null,
        token_env: null,
        github_app_id: 10,
        github_app_installation_id: 20,
        github_app_private_key_env: "GH_APP_KEY",
        github_app_private_key_file: null,
        repos_count: 1,
        discovery_sources_count: 0,
        created_at: "2027-01-01T00:00:00Z",
        updated_at: "2027-01-01T00:00:00Z",
      });
    });

    const client = createApiIndexClient({
      baseUrl: "http://api-index:8081",
      apiToken: "eidos_ak_test",
      fetchImpl: mockFetch,
    });

    await client.listCredentials({ forge: "github", authKind: "github_app", limit: 50, offset: 0 });
    await client.getCredential(4);
    await client.createCredential({
      name: "gh-app-main",
      forge: "github",
      auth_kind: "github_app",
      github_app_id: 10,
      github_app_installation_id: 20,
      github_app_private_key_env: "GH_APP_KEY",
    });
    await client.updateCredential(4, { name: "gh-app-renamed" });
    await client.deleteCredential(4);

    expect(calls[0]?.url).toBe(
      "http://api-index:8081/v1/admin/credentials?forge=github&auth_kind=github_app&limit=50&offset=0",
    );
    expect(calls[1]?.url).toBe("http://api-index:8081/v1/admin/credentials/4");
    expect(calls[2]?.method).toBe("POST");
    expect(calls[2]?.url).toBe("http://api-index:8081/v1/admin/credentials");
    expect(calls[3]?.method).toBe("PATCH");
    expect(calls[3]?.body).toEqual({ name: "gh-app-renamed" });
    expect(calls[4]?.method).toBe("DELETE");
  });

  it("validates and forwards createPortalTicket({ branch, sha }) and listRepoSnapshots", async () => {
    const calls: Array<{ url: string; method: string; body: unknown }> = [];
    const client = createApiIndexClient({
      baseUrl: "http://api-index:8081",
      apiToken: "eidos_ak_test_token",
      fetchImpl: vi.fn(async (input, init) => {
        calls.push({
          url: String(input),
          method: String(init?.method ?? "GET"),
          body: init?.body ? JSON.parse(String(init.body)) : null,
        });
        return Response.json({ items: [], repo_id: 4, default_branch: "main", limit: 15 });
      }),
    });

    await client.createPortalTicket(4, { branch: "release/2.x", sha: "ABCDEF12" });
    await client.listRepoSnapshots(4, { branch: "release/2.x", has_portal: true, limit: 15 });
    expect(calls[0]).toEqual({
      url: "http://api-index:8081/v1/repos/4/portal/ticket",
      method: "POST",
      body: { branch: "release/2.x", sha: "abcdef12" },
    });
    expect(calls[1]?.url).toBe(
      "http://api-index:8081/v1/repos/4/snapshots?branch=release%2F2.x&has_portal=true&limit=15",
    );

    await client.createPortalTicket(4, { branch: "release/2.x", sha: "LATEST" });
    expect(calls[2]).toEqual({
      url: "http://api-index:8081/v1/repos/4/portal/ticket",
      method: "POST",
      body: { branch: "release/2.x", sha: "latest" },
    });

    expect(() => client.createPortalTicket(0, { branch: "main" })).toThrow(ApiIndexError);
    expect(() => client.createPortalTicket(4, { branch: "brücke" })).toThrow(ApiIndexError);
    expect(() => client.createPortalTicket(4, { branch: "main\n" })).toThrow(ApiIndexError);
    expect(() => client.createPortalTicket(4, { sha: "bad-sha" })).toThrow(ApiIndexError);
    expect(() => client.createPortalTicket(4, { sha: "latest\t" })).toThrow(ApiIndexError);
    expect(() => client.listRepoSnapshots(0)).toThrow(ApiIndexError);
    expect(() => client.listRepoSnapshots(4, { branch: "../bad" })).toThrow(ApiIndexError);
    expect(() => client.listRepoSnapshots(4, { branch: "main\t" })).toThrow(ApiIndexError);
    expect(() => client.listRepoSnapshots(4, { limit: 101 })).toThrow(ApiIndexError);
  });

  it("preserves HTTP 400 bulk-import errors[] (M26), forwards listTokens pagination (M27), wraps response.text() errors as 503 (M31), and rejects non-Latin-1 tokens as 401 (L-WEB-2)", async () => {
    // M26: structured per-item errors[] preserved on ApiIndexError
    const bulkErrClient = createApiIndexClient({
      baseUrl: "http://api-index:8081",
      apiToken: "eidos_ak_test",
      fetchImpl: vi.fn(async () =>
        Response.json(
          {
            error: "Bulk import validation failed for 2 item(s).",
            errors: [
              { index: 0, slug: "acme/a", error: "clone_url blocked by SSRF policy" },
              { index: 2, slug: "acme/c", error: "credential_profile_id not found" },
            ],
          },
          { status: 400 },
        ),
      ),
    });
    let caughtBulkErr: unknown;
    try {
      await bulkErrClient.bulkUpsertRepos({ repos: [{ slug: "acme/a", forge: "github" }] });
    } catch (err) {
      caughtBulkErr = err;
    }
    expect(caughtBulkErr).toBeInstanceOf(ApiIndexError);
    expect((caughtBulkErr as ApiIndexError).status).toBe(400);
    expect((caughtBulkErr as ApiIndexError).errors).toEqual([
      { index: 0, slug: "acme/a", error: "clone_url blocked by SSRF policy" },
      { index: 2, slug: "acme/c", error: "credential_profile_id not found" },
    ]);

    // M27: listTokens forwards include_revoked, limit, offset and parses paginated response
    let capturedUrl = "";
    const tokClient = createApiIndexClient({
      baseUrl: "http://api-index:8081",
      apiToken: "eidos_ak_test",
      fetchImpl: vi.fn(async (input) => {
        capturedUrl = String(input);
        return Response.json({ items: [], total: 275, limit: 50, offset: 100 });
      }),
    });
    const tokPage = await tokClient.listTokens({ includeRevoked: false, limit: 50, offset: 100 });
    expect(capturedUrl).toBe(
      "http://api-index:8081/v1/admin/tokens?include_revoked=false&limit=50&offset=100",
    );
    expect(tokPage).toEqual({ items: [], total: 275, limit: 50, offset: 100 });

    // M31: mid-body stream reset / timeout inside response.text() maps cleanly to ApiIndexError(503)
    const midBodyErrClient = createApiIndexClient({
      baseUrl: "http://api-index:8081",
      apiToken: "eidos_ak_test",
      fetchImpl: vi.fn(async () => ({
        status: 200,
        ok: true,
        text: async () => {
          throw new Error("socket hang up mid-body");
        },
      }) as unknown as Response),
    });
    await expect(midBodyErrClient.getOverview()).rejects.toMatchObject({
      status: 503,
      message: expect.stringContaining("socket hang up mid-body"),
    });

    // L-WEB-2: non-Latin-1 / non-ASCII bearer token rejected as 401 before fetch()
    const fetchSpy = vi.fn();
    const badTokClient = createApiIndexClient({
      baseUrl: "http://api-index:8081",
      apiToken: "eidos_ak_☃_unicode",
      fetchImpl: fetchSpy as unknown as typeof fetch,
    });
    await expect(badTokClient.getOverview()).rejects.toMatchObject({ status: 401 });
    expect(fetchSpy).not.toHaveBeenCalled();
  });
});
