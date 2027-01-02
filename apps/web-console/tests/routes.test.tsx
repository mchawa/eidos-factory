import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createRoutesStub } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import { resolvePortalProxyOrigin } from "../app/config/env.server";
import { createSessionCookie } from "../app/lib/session.server";
import type {
  AdminOverviewPayload,
  AdminRepoItem,
  ApiTokenRecord,
  AuditEventRecord,
  DiscoverySourceRecord,
  IndexJobRecord,
  ServerSettingsRecord,
} from "../app/lib/types";
import ConsoleLayout, { shouldRevalidate } from "../app/routes/console-layout";
import { loader as healthzLoader } from "../app/routes/healthz";
import * as rootModule from "../app/root";
import LoginPage from "../app/routes/login";
import JobsQueuePage, {
  action as jobsAction,
  ErrorBoundary as JobsErrorBoundary,
  loader as jobsLoader,
  meta as jobsMeta,
} from "../app/routes/jobs";
import {
  action as portalProxyAction,
  loader as portalProxyLoader,
} from "../app/routes/portal-proxy";
import {
  action as repoPortalOpenAction,
  loader as repoPortalOpenLoader,
} from "../app/routes/repo-portal-open";
import {
  action as repoSnapshotsAction,
  loader as repoSnapshotsLoader,
} from "../app/routes/repo-snapshots";
import ReposOverviewPage, {
  action as reposAction,
  ErrorBoundary as ReposErrorBoundary,
  loader as reposLoader,
  meta as reposMeta,
} from "../app/routes/repos";
import ServerSettingsPage, {
  action as settingsAction,
  discoveryStatusTone,
  ErrorBoundary as SettingsErrorBoundary,
  loader as settingsLoader,
  meta as settingsMeta,
} from "../app/routes/settings";
import ApiTokensPage, {
  action as tokensAction,
  ErrorBoundary as TokensErrorBoundary,
  loader as tokensLoader,
  meta as tokensMeta,
} from "../app/routes/tokens";

const VALID_SECRET = "web-console-route-test-secret-0123456789ab";
const TEST_ADMIN_TOKEN = "eidos_ak_test_route_admin_0001";

const SAMPLE_SETTINGS: ServerSettingsRecord = {
  enable_embeddings: true,
  default_history_depth: 500,
  default_max_snapshots: 5,
  default_poll_interval_seconds: 300,
  public_api_url: "https://index.acme.internal",
  default_rate_limit_rpm: 120,
  presigned_redirect_enabled: true,
  presigned_ttl_seconds: 300,
  portal_enabled: true,
  updated_at: "2026-12-30T11:55:00Z",
};

const SAMPLE_OVERVIEW: AdminOverviewPayload = {
  repos_total: 2,
  repos_enabled: 2,
  repos_indexed: 2,
  snapshots_total: 3,
  jobs_queued: 1,
  jobs_running: 1,
  jobs_failed: 1,
  tokens_active: 2,
  storage: {
    backend: "s3",
    healthy: true,
    bucket: "eidos-snapshots",
    endpoint: "http://rustfs:9000",
    error: null,
  },
  embed_service: {
    enabled: true,
    configured: true,
    healthy: true,
    ready: true,
    workers_ready: 2,
    workers_total: 2,
    model_id: "harrier-oss-v1-270m",
    embedding_dim: 768,
    error: null,
  },
  database: { healthy: true, error: null },
  settings: SAMPLE_SETTINGS,
};

const SAMPLE_REPOS: AdminRepoItem[] = [
  {
    id: 1,
    forge: "github",
    slug: "acme/payments",
    default_branch: "main",
    clone_url: "https://github.com/acme/payments.git",
    token_env: "GITHUB_TOKEN",
    webhook_secret_env: "GITHUB_WEBHOOK_SECRET",
    enabled: true,
    index_enabled: true,
    portal_enabled: true,
    history_depth: 250,
    max_snapshots: 5,
    poll_interval_seconds: 120,
    last_polled_at: "2026-12-30T11:58:00Z",
    last_remote_sha: "abcdef1234567890abcdef1234567890abcdef12",
    poll_failure_count: 0,
    next_poll_at: "2026-12-30T12:00:00Z",
    created_at: "2026-12-29T00:00:00Z",
    updated_at: "2026-12-30T11:58:00Z",
    snapshot_count: 2,
    latest_snapshot: {
      id: 11,
      repo_id: 1,
      commit_sha: "abcdef1234567890abcdef1234567890abcdef12",
      branch: "main",
      schema_version: "2.28.0",
      embedding_schema_version: "1",
      uncompressed_sha256: "a".repeat(64),
      uncompressed_bytes: 2_097_152,
      zstd_object_key: "snapshots/repo-1/abcdef12/2.28.0_1/aaaaaaaaaaaaaaaa/index.db.zst",
      zstd_sha256: "b".repeat(64),
      zstd_bytes: 524_288,
      gzip_object_key: "snapshots/repo-1/abcdef12/2.28.0_1/aaaaaaaaaaaaaaaa/index.db.gz",
      gzip_sha256: "c".repeat(64),
      gzip_bytes: 655_360,
      has_embeddings: true,
      embedding_warning: null,
      portal_prefix: "portals/repo-1/abcdef1234567890abcdef1234567890abcdef12",
      portal_built_at: "2026-12-30T11:50:00Z",
      portal_warning: null,
      is_latest: true,
      built_at: "2026-12-30T11:50:00Z",
      build_duration_ms: 4200,
    },
    active_job: null,
  },
  {
    id: 2,
    forge: "gitlab",
    slug: "acme/billing",
    default_branch: "trunk",
    clone_url: "https://gitlab.example.com/acme/billing.git",
    token_env: "GITLAB_TOKEN",
    webhook_secret_env: "GITLAB_WEBHOOK_TOKEN",
    enabled: true,
    index_enabled: true,
    history_depth: null,
    max_snapshots: null,
    poll_interval_seconds: null,
    last_polled_at: null,
    last_remote_sha: null,
    poll_failure_count: 0,
    next_poll_at: null,
    created_at: "2026-12-29T01:00:00Z",
    updated_at: "2026-12-30T11:50:00Z",
    snapshot_count: 1,
    latest_snapshot: null,
    active_job: {
      id: 42,
      repo_id: 2,
      repo_slug: "acme/billing",
      requested_sha: "11223344556677889900aabbccddeeff11223344",
      branch: "trunk",
      trigger_source: "webhook",
      status: "running",
      priority: 100,
      attempts: 1,
      max_attempts: 3,
      run_after: "2026-12-30T11:55:00Z",
      worker_id: "worker-indexer-0",
      lease_expires_at: "2026-12-30T12:05:00Z",
      started_at: "2026-12-30T11:59:00Z",
      finished_at: null,
      snapshot_id: null,
      error_message: null,
      created_at: "2026-12-30T11:58:00Z",
      updated_at: "2026-12-30T11:59:00Z",
    },
  },
];

const SAMPLE_JOBS: IndexJobRecord[] = [
  SAMPLE_REPOS[1]!.active_job!,
  {
    id: 41,
    repo_id: 1,
    repo_slug: "acme/payments",
    requested_sha: "deadbeef1234567890abcdef1234567890abcdef",
    branch: "main",
    trigger_source: "admin",
    status: "failed",
    priority: 100,
    attempts: 3,
    max_attempts: 3,
    run_after: "2026-12-30T11:00:00Z",
    worker_id: "worker-indexer-1",
    lease_expires_at: null,
    started_at: "2026-12-30T11:00:10Z",
    finished_at: "2026-12-30T11:00:45Z",
    snapshot_id: null,
    error_message: "git fetch exited 128: remote hung up unexpectedly",
    created_at: "2026-12-30T11:00:00Z",
    updated_at: "2026-12-30T11:00:45Z",
  },
];

const SAMPLE_TOKENS: ApiTokenRecord[] = [
  {
    id: 7,
    name: "payments-dev-read",
    token_prefix: "eidos_rk_000001",
    role: "read",
    scope_mode: "selected_repos",
    repo_ids: [1],
    rate_limit_rpm: 60,
    expires_at: "2027-03-30T00:00:00Z",
    revoked_at: null,
    last_used_at: "2026-12-30T11:55:00Z",
    created_by: "ops@acme",
    created_at: "2026-12-20T00:00:00Z",
  },
];

const SAMPLE_AUDIT: AuditEventRecord[] = [
  {
    id: 901,
    actor: "ops@acme",
    action: "repos.bulk_upsert",
    target_type: "repo",
    target_id: "bulk:2",
    details: { created: 2, updated: 0 },
    created_at: "2026-12-30T11:45:00Z",
  },
];

const SAMPLE_DISCOVERY_SOURCE: DiscoverySourceRecord = {
  id: 3,
  forge: "github",
  org_or_group: "acme-eng",
  api_base_url: "https://ghe.acme.internal/api/v3",
  token_env: "GITHUB_TOKEN",
  webhook_secret_env: "GITHUB_WEBHOOK_SECRET",
  require_eidos_dir: true,
  topic_filter: ["eidos"],
  include_regex: "^acme-eng/",
  exclude_regex: "-deprecated$",
  default_index_enabled: true,
  auto_provision_webhook: true,
  sync_interval_seconds: 3600,
  enabled: true,
  last_synced_at: "2026-12-30T11:50:00Z",
  last_error: null,
  last_discovered_count: 14,
  last_registered_count: 2,
  last_disabled_count: 1,
  sync_requested_at: null,
  next_sync_at: "2026-12-30T12:50:00Z",
  sync_failure_count: 0,
  created_at: "2026-12-29T00:00:00Z",
  updated_at: "2026-12-30T11:50:00Z",
};

async function withAdminCookie(fn: (cookie: string) => Promise<void>) {
  const prevSecret = process.env.CONSOLE_SESSION_SECRET;
  const prevApiUrl = process.env.API_INDEX_URL;
  process.env.CONSOLE_SESSION_SECRET = VALID_SECRET;
  process.env.API_INDEX_URL = "http://api-index.test:8081";
  try {
    const setCookie = createSessionCookie({ token: TEST_ADMIN_TOKEN, actor: "ops@acme" });
    await fn(setCookie.split(";")[0] ?? "");
  } finally {
    if (prevSecret === undefined) delete process.env.CONSOLE_SESSION_SECRET;
    else process.env.CONSOLE_SESSION_SECRET = prevSecret;
    if (prevApiUrl === undefined) delete process.env.API_INDEX_URL;
    else process.env.API_INDEX_URL = prevApiUrl;
  }
}

describe("Web Console direct api-index routes & workflows (INV-WEB-CONSOLE-ROUTES-AND-WORKFLOWS)", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  // INV-WEB-CONSOLE-ROUTES-AND-WORKFLOWS
  it("test_console_repos_bulk_import_jobs_tokens_and_settings", async () => {
    // 1. /healthz returns HTTP 200 without any upstream DB or api-index dependency
    const healthRes = healthzLoader();
    expect(healthRes.status).toBe(200);
    expect(await healthRes.json()).toEqual({
      status: "ok",
      service: "eidos-factory-web-console",
    });

    // 2. React Router v8 MetaFunction uses { loaderData } cleanly on all 4 screens
    expect(reposMeta({ loaderData: { total: 105 } } as never)[0]).toEqual({
      title: "Repositories (105) — Eidos Remote Index Console",
    });
    expect(jobsMeta({ loaderData: { total: 12 } } as never)[0]).toEqual({
      title: "Index Jobs (12) — Eidos Remote Index Console",
    });
    expect(tokensMeta({ loaderData: { tokens: SAMPLE_TOKENS } } as never)[0]).toEqual({
      title: "API Tokens (1) — Eidos Remote Index Console",
    });
    expect(settingsMeta({ loaderData: { auditTotal: 8 } } as never)[0]).toEqual({
      title: "Settings & Audit (8) — Eidos Remote Index Console",
    });

    // 3. Layout shouldRevalidate skips same-route GET filter updates and refreshes on mutations
    expect(
      shouldRevalidate({
        currentUrl: new URL("http://console.local/jobs"),
        nextUrl: new URL("http://console.local/jobs?status=failed"),
        formMethod: undefined,
        defaultShouldRevalidate: true,
      } as never),
    ).toBe(false);
    expect(
      shouldRevalidate({
        currentUrl: new URL("http://console.local/jobs"),
        nextUrl: new URL("http://console.local/jobs?status=failed"),
        formMethod: "POST",
        defaultShouldRevalidate: true,
      } as never),
    ).toBe(true);

    // 4. End-to-end server loaders & actions directly targeting api-index /v1/admin/*
    await withAdminCookie(async (cookie) => {
      const requests: Array<{ url: string; method: string; body: unknown }> = [];
      vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
        const url = String(input);
        const method = String(init?.method ?? "GET");
        const body = init?.body ? JSON.parse(String(init.body)) : null;
        requests.push({ url, method, body });

        if (url.includes("/v1/admin/repos/bulk") && method === "POST") {
          return Response.json({ created: 2, updated: 0, jobs_enqueued: 2 }, { status: 201 });
        }
        if (url.includes("/v1/admin/repos/1/rebuild") && method === "POST") {
          return Response.json(
            { job: { ...SAMPLE_JOBS[0], id: 99, repo_id: 1, status: "queued" } },
            { status: 202 },
          );
        }
        if (url.includes("/v1/admin/repos/1") && method === "PATCH") {
          return Response.json({ ...SAMPLE_REPOS[0], default_branch: "release" });
        }
        if (url.includes("/v1/admin/repos/2") && method === "DELETE") {
          return Response.json({ deleted: true, repo_id: 2 });
        }
        if (url.includes("/v1/admin/repos") && method === "POST") {
          return Response.json({ ...SAMPLE_REPOS[0], id: 3, slug: "acme/search" }, { status: 201 });
        }
        if (url.includes("/v1/admin/repos") && method === "GET") {
          return Response.json({ items: SAMPLE_REPOS, total: 2, limit: 50, offset: 0 });
        }
        if (url.includes("/v1/admin/jobs/41/retry") && method === "POST") {
          return Response.json({ ...SAMPLE_JOBS[1], id: 43, status: "queued" }, { status: 202 });
        }
        if (url.includes("/v1/admin/jobs/42/cancel") && method === "POST") {
          return Response.json({ ...SAMPLE_JOBS[0], status: "cancelled" });
        }
        if (url.includes("/v1/admin/jobs") && method === "GET") {
          return Response.json({ items: SAMPLE_JOBS, total: 2, limit: 50, offset: 0 });
        }
        if (url.includes("/v1/admin/tokens") && method === "POST") {
          return Response.json(
            {
              token: { ...SAMPLE_TOKENS[0], id: 8, name: "ci-reader" },
              plaintext_token: "eidos_rk_reveal_once_sample_value",
            },
            { status: 201 },
          );
        }
        if (url.includes("/v1/admin/tokens/7") && method === "DELETE") {
          return Response.json({ revoked: true, token_id: 7 });
        }
        if (url.includes("/v1/admin/tokens") && method === "GET") {
          return Response.json({ items: SAMPLE_TOKENS, total: 1 });
        }
        if (url.includes("/v1/admin/settings") && method === "PUT") {
          return Response.json(SAMPLE_SETTINGS);
        }
        if (url.includes("/v1/admin/settings") && method === "GET") {
          return Response.json(SAMPLE_SETTINGS);
        }
        if (url.includes("/v1/admin/audit") && method === "GET") {
          return Response.json({ items: SAMPLE_AUDIT, total: 1, limit: 50, offset: 0 });
        }
        if (url.includes("/v1/admin/discovery-sources/3/sync") && method === "POST") {
          return Response.json(
            { status: "queued", discovery_source: { ...SAMPLE_DISCOVERY_SOURCE, sync_requested_at: "2026-12-30T12:00:00Z" } },
            { status: 202 },
          );
        }
        if (url.includes("/v1/admin/discovery-sources/3") && method === "PATCH") {
          return Response.json({ ...SAMPLE_DISCOVERY_SOURCE, enabled: false });
        }
        if (url.includes("/v1/admin/discovery-sources/3") && method === "DELETE") {
          return Response.json({ deleted: true, discovery_source_id: 3 });
        }
        if (url.includes("/v1/admin/discovery-sources") && method === "POST") {
          return Response.json(SAMPLE_DISCOVERY_SOURCE, { status: 201 });
        }
        if (url.includes("/v1/admin/discovery-sources") && method === "GET") {
          return Response.json({ items: [SAMPLE_DISCOVERY_SOURCE], total: 1, limit: 200, offset: 0 });
        }
        return Response.json(SAMPLE_OVERVIEW);
      });

      // Repos loader & actions: create, edit, delete, rebuild, bulk YAML import
      const reposLoaded = await reposLoader({
        request: new Request("http://console.local/?q=acme&forge=github", {
          headers: { Cookie: cookie },
        }),
        params: {},
        context: {},
      } as never);
      expect(reposLoaded.repos).toHaveLength(2);
      expect(reposLoaded.settings?.public_api_url).toBe("https://index.acme.internal");

      const postForm = (
        fn: (args: never) => Promise<unknown>,
        url: string,
        fields: Record<string, string | string[]>,
      ) => {
        const fd = new FormData();
        for (const [k, v] of Object.entries(fields)) {
          if (Array.isArray(v)) {
            for (const item of v) fd.append(k, item);
          } else {
            fd.set(k, v);
          }
        }
        return fn({
          request: new Request(url, {
            method: "POST",
            headers: { Cookie: cookie, Origin: new URL(url).origin },
            body: fd,
          }),
          params: {},
          context: {},
        } as never);
      };

      expect(
        await postForm(reposAction, "http://console.local/", {
          intent: "save_repo",
          slug: "acme/search",
          forge: "github",
          default_branch: "main",
          tracked_branches: "main, release/*",
          clone_url: "https://github.com/acme/search.git",
          token_env: "GITHUB_TOKEN",
          enabled: "on",
          index_enabled: "on",
          trigger_rebuild: "on",
        }),
      ).toMatchObject({ ok: true, message: expect.stringContaining("acme/search") });

      // Reject non-HTTPS clone_url, invalid tracked_branches, and reserved control-plane env var refs with HTTP 400
      const badBranchesRes = (await postForm(reposAction, "http://console.local/", {
        intent: "save_repo",
        slug: "acme/bad-br",
        forge: "github",
        tracked_branches: "main, release/***",
      })) as Response;
      expect(badBranchesRes.status).toBe(400);

      const badCloneRes = (await postForm(reposAction, "http://console.local/", {
        intent: "save_repo",
        slug: "acme/local",
        forge: "bare_git",
        clone_url: "file:///etc/passwd",
      })) as Response;
      expect(badCloneRes.status).toBe(400);

      const badSecretRefRes = (await postForm(reposAction, "http://console.local/", {
        intent: "save_repo",
        slug: "acme/leak",
        forge: "github",
        token_env: "DATABASE_URL",
      })) as Response;
      expect(badSecretRefRes.status).toBe(400);

      // Bulk YAML import posts to POST /v1/admin/repos/bulk
      const bulkYaml = [
        "repos:",
        "  - slug: acme/one",
        "    forge: github",
        "    clone_url: https://github.com/acme/one.git",
        "  - slug: acme/two",
        "    forge: gitlab",
        "    clone_url: https://gitlab.example.com/acme/two.git",
      ].join("\n");
      expect(
        await postForm(reposAction, "http://console.local/", {
          intent: "bulk_import",
          manifest: bulkYaml,
          trigger_rebuild: "on",
        }),
      ).toMatchObject({ ok: true, message: expect.stringContaining("2 created") });

      // Rebuild Now posts to POST /v1/admin/repos/1/rebuild (default and explicit branch)
      expect(
        await postForm(reposAction, "http://console.local/", {
          intent: "rebuild_repo",
          repo_id: "1",
        }),
      ).toMatchObject({ ok: true, message: expect.stringContaining("job #99") });
      expect(
        await postForm(reposAction, "http://console.local/", {
          intent: "rebuild_repo",
          repo_id: "1",
          branch: "release/2.x",
        }),
      ).toMatchObject({ ok: true, message: expect.stringContaining("release/2.x") });

      // Edit repo uses PATCH /v1/admin/repos/1
      expect(
        await postForm(reposAction, "http://console.local/", {
          intent: "save_repo",
          repo_id: "1",
          forge: "github",
          default_branch: "release",
          enabled: "on",
          index_enabled: "on",
        }),
      ).toMatchObject({ ok: true });

      // Delete repo uses DELETE /v1/admin/repos/2
      expect(
        await postForm(reposAction, "http://console.local/", {
          intent: "delete_repo",
          repo_id: "2",
        }),
      ).toMatchObject({ ok: true });

      // Jobs loader & retry/cancel actions
      const jobsLoaded = await jobsLoader({
        request: new Request("http://console.local/jobs?status=failed&repo_id=1", {
          headers: { Cookie: cookie },
        }),
        params: {},
        context: {},
      } as never);
      expect(jobsLoaded.jobs).toHaveLength(2);

      expect(
        await postForm(jobsAction, "http://console.local/jobs", {
          intent: "retry_job",
          job_id: "41",
        }),
      ).toMatchObject({ ok: true, message: expect.stringContaining("job #43") });

      expect(
        await postForm(jobsAction, "http://console.local/jobs", {
          intent: "cancel_job",
          job_id: "42",
        }),
      ).toMatchObject({ ok: true, message: expect.stringContaining("Cancelled job #42") });

      // Tokens loader, create (reveal-once), admin+selected_repos 400 guard, and revoke
      const tokensLoaded = await tokensLoader({
        request: new Request("http://console.local/tokens", { headers: { Cookie: cookie } }),
        params: {},
        context: {},
      } as never);
      expect(tokensLoaded.tokens).toHaveLength(1);

      const adminSelectedErr = (await postForm(tokensAction, "http://console.local/tokens", {
        intent: "create_token",
        name: "bad-admin",
        role: "admin",
        scope_mode: "selected_repos",
        repo_ids: ["1"],
      })) as Response;
      expect(adminSelectedErr.status).toBe(400);

      const createdTokRes = (await postForm(tokensAction, "http://console.local/tokens", {
        intent: "create_token",
        name: "ci-reader",
        role: "read",
        scope_mode: "selected_repos",
        repo_ids: ["1"],
        rate_limit_rpm: "90",
        expires_in_days: "30",
      })) as Response;
      expect(createdTokRes).toBeInstanceOf(Response);
      expect(createdTokRes.status).toBe(200);
      expect(createdTokRes.headers.get("Cache-Control")).toBe("no-store");
      expect(await createdTokRes.json()).toMatchObject({
        ok: true,
        createdToken: { plaintext_token: "eidos_rk_reveal_once_sample_value" },
      });

      const revokedTokRes = (await postForm(tokensAction, "http://console.local/tokens", {
        intent: "revoke_token",
        token_id: "7",
      })) as Response;
      expect(revokedTokRes).toBeInstanceOf(Response);
      expect(revokedTokRes.headers.get("Cache-Control")).toBe("no-store");
      expect(await revokedTokRes.json()).toMatchObject({
        ok: true,
        message: expect.stringContaining("#7"),
      });

      // Settings & Audit loader + PUT /v1/admin/settings + validation
      const settingsLoaded = await settingsLoader({
        request: new Request("http://console.local/settings?actor=ops@acme", {
          headers: { Cookie: cookie },
        }),
        params: {},
        context: {},
      } as never);
      expect(settingsLoaded.audit).toHaveLength(1);
      expect(settingsLoaded.discoverySources).toHaveLength(1);
      expect(settingsLoaded.discoverySources[0].org_or_group).toBe("acme-eng");

      expect(
        await postForm(settingsAction, "http://console.local/settings", {
          intent: "create_discovery_source",
          forge: "github",
          org_or_group: "acme-eng",
          token_env: "GITHUB_TOKEN",
          webhook_secret_env: "GITHUB_WEBHOOK_SECRET",
          topic_filter: "eidos, backend",
          include_regex: "^acme-eng/",
          sync_interval_seconds: "3600",
          require_eidos_dir: "on",
          default_index_enabled: "on",
          enabled: "on",
        }),
      ).toMatchObject({ ok: true, intent: "create_discovery_source" });

      expect(
        await postForm(settingsAction, "http://console.local/settings", {
          intent: "update_discovery_source",
          source_id: "3",
          api_base_url: "http://gitlab.internal:8080",
          token_env: "A",
          webhook_secret_env: "GITHUB_WEBHOOK_SECRET",
          topic_filter: "eidos, platform",
          include_regex: "^(?P<team>[a-z]+)/svc-[0-9]{1,3}$",
          exclude_regex: "",
          sync_interval_seconds: "1800",
          require_eidos_dir: "on",
          default_index_enabled: "on",
          auto_provision_webhook: "on",
          enabled: "on",
        }),
      ).toMatchObject({ ok: true, intent: "update_discovery_source" });

      // Clearing optional nullable fields explicitly sends null / [] in PATCH body
      expect(
        await postForm(settingsAction, "http://console.local/settings", {
          intent: "update_discovery_source",
          source_id: "3",
          api_base_url: "",
          token_env: "",
          webhook_secret_env: "",
          topic_filter: "",
          include_regex: "",
          exclude_regex: "",
          sync_interval_seconds: "0",
        }),
      ).toMatchObject({ ok: true, intent: "update_discovery_source" });

      const clearPatch = requests
        .filter((r) => r.url.includes("/v1/admin/discovery-sources/3") && r.method === "PATCH")
        .at(-1);
      expect(clearPatch?.body).toEqual({
        api_base_url: null,
        token_env: null,
        webhook_secret_env: null,
        require_eidos_dir: false,
        topic_filter: [],
        include_regex: null,
        exclude_regex: null,
        default_index_enabled: false,
        auto_provision_webhook: false,
        sync_interval_seconds: 0,
        enabled: false,
      });

      const unknownIntentRes = (await postForm(settingsAction, "http://console.local/settings", {
        intent: "nonexistent_intent",
      })) as Response;
      expect(unknownIntentRes.status).toBe(400);

      // discoveryStatusTone prioritizes sync_requested_at ("sync queued") over !enabled ("paused")
      expect(
        discoveryStatusTone({
          ...SAMPLE_DISCOVERY_SOURCE,
          enabled: false,
          sync_requested_at: "2026-12-30T12:00:00Z",
        }),
      ).toEqual({ value: "syncing", tone: "info", label: "sync queued" });
      expect(
        discoveryStatusTone({
          ...SAMPLE_DISCOVERY_SOURCE,
          enabled: false,
          sync_requested_at: null,
        }),
      ).toEqual({ value: "paused", tone: "neutral", label: "paused" });

      expect(
        await postForm(settingsAction, "http://console.local/settings", {
          intent: "sync_discovery_source",
          source_id: "3",
        }),
      ).toMatchObject({ ok: true, intent: "sync_discovery_source" });

      expect(
        await postForm(settingsAction, "http://console.local/settings", {
          intent: "toggle_discovery_source",
          source_id: "3",
          enabled: "false",
        }),
      ).toMatchObject({ ok: true, intent: "toggle_discovery_source" });

      expect(
        await postForm(settingsAction, "http://console.local/settings", {
          intent: "delete_discovery_source",
          source_id: "3",
        }),
      ).toMatchObject({ ok: true, intent: "delete_discovery_source" });

      const badDiscToken = (await postForm(settingsAction, "http://console.local/settings", {
        intent: "create_discovery_source",
        forge: "github",
        org_or_group: "acme-eng",
        token_env: "ghp_raw_secret_not_allowed",
        sync_interval_seconds: "3600",
      })) as Response;
      expect(badDiscToken.status).toBe(400);

      expect(
        await postForm(settingsAction, "http://console.local/settings", {
          enable_embeddings: "on",
          default_history_depth: "600",
          default_max_snapshots: "8",
          default_poll_interval_seconds: "180",
          public_api_url: "https://index.acme.internal",
          default_rate_limit_rpm: "240",
          presigned_redirect_enabled: "on",
          presigned_ttl_seconds: "600",
        }),
      ).toMatchObject({ ok: true });

      const badTtlRes = (await postForm(settingsAction, "http://console.local/settings", {
        default_history_depth: "500",
        default_max_snapshots: "5",
        default_poll_interval_seconds: "300",
        default_rate_limit_rpm: "120",
        presigned_ttl_seconds: "5",
      })) as Response;
      expect(badTtlRes.status).toBe(400);

      // Verify all expected direct /v1/admin/* API paths were called
      expect(requests.some((r) => r.url.includes("/v1/admin/repos/bulk") && r.method === "POST")).toBe(true);
      expect(requests.some((r) => r.url.includes("/v1/admin/repos/1/rebuild") && r.method === "POST")).toBe(true);
      expect(requests.some((r) => r.url.includes("/v1/admin/repos/1") && r.method === "PATCH")).toBe(true);
      expect(requests.some((r) => r.url.includes("/v1/admin/jobs/41/retry") && r.method === "POST")).toBe(true);
      expect(requests.some((r) => r.url.includes("/v1/admin/jobs/42/cancel") && r.method === "POST")).toBe(true);
      expect(requests.some((r) => r.url.includes("/v1/admin/tokens") && r.method === "POST")).toBe(true);
      expect(requests.some((r) => r.url.includes("/v1/admin/tokens/7") && r.method === "DELETE")).toBe(true);
      expect(requests.some((r) => r.url.includes("/v1/admin/settings") && r.method === "PUT")).toBe(true);
      expect(requests.some((r) => r.url.includes("/v1/admin/discovery-sources") && r.method === "POST")).toBe(true);
      expect(requests.some((r) => r.url.includes("/v1/admin/discovery-sources/3/sync") && r.method === "POST")).toBe(true);
      expect(requests.some((r) => r.url.includes("/v1/admin/discovery-sources/3") && r.method === "PATCH")).toBe(true);
      expect(requests.some((r) => r.url.includes("/v1/admin/discovery-sources/3") && r.method === "DELETE")).toBe(true);
    });
  });

  it("renders /, /jobs, /tokens, and /settings screens with bulk import, reveal-once token delivery, and health panels", async () => {
    const user = userEvent.setup();
    const writeTextMock = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: writeTextMock },
      configurable: true,
    });

    const submitted: Array<{ route: string; fields: Record<string, string> }> = [];
    const readForm = async (request: Request) => {
      const fd = await request.formData();
      const fields: Record<string, string> = {};
      for (const [k, v] of fd.entries()) fields[k] = String(v);
      return fields;
    };

    const AppStub = createRoutesStub([
      {
        path: "/",
        Component: ConsoleLayout,
        HydrateFallback: () => null,
        loader: () => ({
          actor: "ops@acme",
          expiresAt: "2026-12-31T00:00:00Z",
          overview: SAMPLE_OVERVIEW,
          backendError: null,
        }),
        children: [
          {
            index: true,
            Component: ReposOverviewPage,
            HydrateFallback: () => null,
            loader: () => ({
              repos: SAMPLE_REPOS,
              total: 2,
              page: 1,
              pageSize: 50,
              filters: { q: "", forge: "", enabled: "" },
              settings: SAMPLE_SETTINGS,
              serverNowMs: Date.parse("2026-12-30T12:00:00Z"),
            }),
            action: async ({ request }) => {
              const fields = await readForm(request);
              submitted.push({ route: "/", fields });
              return { ok: true, message: `Handled ${fields.intent}` };
            },
          },
          {
            path: "jobs",
            Component: JobsQueuePage,
            HydrateFallback: () => null,
            loader: () => ({
              jobs: SAMPLE_JOBS,
              total: 2,
              page: 1,
              pageSize: 50,
              filters: { status: "", repoId: "" },
              serverNowMs: Date.parse("2026-12-30T12:00:00Z"),
            }),
            action: async ({ request }) => {
              const fields = await readForm(request);
              submitted.push({ route: "/jobs", fields });
              return { ok: true, message: `Job ${fields.intent} ok` };
            },
          },
          {
            path: "tokens",
            Component: ApiTokensPage,
            HydrateFallback: () => null,
            loader: () => ({
              tokens: SAMPLE_TOKENS,
              repos: SAMPLE_REPOS,
              serverNowMs: Date.parse("2026-12-30T12:00:00Z"),
            }),
            action: async ({ request }) => {
              const fields = await readForm(request);
              submitted.push({ route: "/tokens", fields });
              if (fields.intent === "create_token") {
                return {
                  ok: true,
                  message: "Token created.",
                  createdToken: {
                    token: { ...SAMPLE_TOKENS[0], id: 9, name: fields.name || "new-tok" },
                    plaintext_token: "eidos_rk_revealed_once_plaintext_secret",
                  },
                };
              }
              return { ok: true, message: "Token revoked." };
            },
          },
          {
            path: "settings",
            Component: ServerSettingsPage,
            HydrateFallback: () => null,
            loader: () => ({
              settings: SAMPLE_SETTINGS,
              audit: SAMPLE_AUDIT,
              auditTotal: 1,
              discoverySources: [SAMPLE_DISCOVERY_SOURCE],
              discoveryTotal: 1,
              page: 1,
              pageSize: 50,
              filters: { actor: "", action: "", targetType: "" },
              serverNowMs: Date.parse("2026-12-30T12:00:00Z"),
            }),
            action: async ({ request }) => {
              const fields = await readForm(request);
              submitted.push({ route: "/settings", fields });
              const intent = fields.intent || "save_settings";
              if (intent === "update_discovery_source") {
                return { ok: true, intent, message: "Updated discovery source github:acme-eng." };
              }
              return { ok: true, intent, message: "Settings saved." };
            },
          },
        ],
      },
    ]);

    render(<AppStub initialEntries={["/"]} />);
    expect(await screen.findByText("Repositories & Snapshots")).toBeInTheDocument();
    expect(screen.getByText("acme/payments")).toBeInTheDocument();
    expect(screen.getByText("abcdef12")).toBeInTheDocument();
    expect(screen.getByText("512.0 KiB zstd", { exact: false })).toBeInTheDocument();

    // Open Bulk Import sheet, load YAML example, verify live preview & submit
    await user.click(screen.getByRole("button", { name: /Bulk Import/i }));
    const bulkDialog = await screen.findByRole("dialog");
    await user.click(within(bulkDialog).getByRole("button", { name: "Load YAML Example" }));
    expect(within(bulkDialog).getByText(/Validated 2 repositories ready to import/i)).toBeInTheDocument();
    await user.click(within(bulkDialog).getByRole("button", { name: /Import 2 Repos/i }));
    await waitFor(() => {
      expect(submitted.some((s) => s.route === "/" && s.fields.intent === "bulk_import")).toBe(true);
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });

    // Trigger Rebuild Now on repo #1
    await user.click(document.getElementById("rebuild-repo-1-btn")!);
    await waitFor(() => {
      expect(
        submitted.some(
          (s) => s.route === "/" && s.fields.intent === "rebuild_repo" && s.fields.repo_id === "1",
        ),
      ).toBe(true);
    });

    // Delete repo #2 requires AlertDialog confirmation
    await user.click(screen.getByRole("button", { name: "Delete repository acme/billing" }));
    const deleteAlert = await screen.findByRole("alertdialog");
    await user.click(within(deleteAlert).getByRole("button", { name: "Delete Repository" }));
    await waitFor(() => {
      expect(
        submitted.some(
          (s) => s.route === "/" && s.fields.intent === "delete_repo" && s.fields.repo_id === "2",
        ),
      ).toBe(true);
      expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    });

    // Navigate to /jobs, trigger Retry on failed job #41, and Cancel running job #42 via AlertDialog
    await user.click(screen.getByRole("link", { name: /Index Jobs/i }));
    expect(await screen.findByText("Index Job Queue")).toBeInTheDocument();
    expect(screen.getByText("worker-indexer-0")).toBeInTheDocument();
    await user.click(document.getElementById("retry-job-41-btn")!);
    await waitFor(() => {
      expect(
        submitted.some(
          (s) => s.route === "/jobs" && s.fields.intent === "retry_job" && s.fields.job_id === "41",
        ),
      ).toBe(true);
    });
    await user.click(document.getElementById("cancel-job-42-btn")!);
    const cancelJobAlert = await screen.findByRole("alertdialog");
    await user.click(within(cancelJobAlert).getByRole("button", { name: "Cancel Job" }));
    await waitFor(() => {
      expect(
        submitted.some(
          (s) => s.route === "/jobs" && s.fields.intent === "cancel_job" && s.fields.job_id === "42",
        ),
      ).toBe(true);
      expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    });

    // Navigate to /tokens, verify admin scope lock + selected_repos picker, create a token, reveal-once + Copy + Dismiss, and revoke
    await user.click(screen.getByRole("link", { name: /API Tokens/i }));
    expect(await screen.findByText("Managed API Tokens (1)")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Create API Token/i }));
    const tokenDialog = await screen.findByRole("dialog");
    await user.selectOptions(within(tokenDialog).getByLabelText("Role"), "admin");
    expect(within(tokenDialog).getByLabelText("Repository Scope")).toBeDisabled();
    expect(within(tokenDialog).getByLabelText("Repository Scope")).toHaveValue("all_repos");
    await user.selectOptions(within(tokenDialog).getByLabelText("Role"), "read");
    await user.selectOptions(within(tokenDialog).getByLabelText("Repository Scope"), "selected_repos");
    await user.click(within(tokenDialog).getByText("acme/payments"));
    await user.type(within(tokenDialog).getByLabelText("Token Name"), "dev-laptop-read");
    await user.click(within(tokenDialog).getByRole("button", { name: "Create Token" }));

    expect(await screen.findByText("eidos_rk_revealed_once_plaintext_secret")).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    await user.click(screen.getByRole("button", { name: "Copy plaintext API token" }));
    await waitFor(() => {
      expect(writeTextMock).toHaveBeenCalledWith("eidos_rk_revealed_once_plaintext_secret");
    });
    await user.click(screen.getByRole("button", { name: /I have saved this token/i }));
    expect(screen.queryByText("eidos_rk_revealed_once_plaintext_secret")).not.toBeInTheDocument();

    await user.click(document.getElementById("revoke-token-7-btn")!);
    const revokeAlert = await screen.findByRole("alertdialog");
    await user.click(within(revokeAlert).getByRole("button", { name: "Revoke Token" }));
    await waitFor(() => {
      expect(
        submitted.some(
          (s) => s.route === "/tokens" && s.fields.intent === "revoke_token" && s.fields.token_id === "7",
        ),
      ).toBe(true);
      expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    });

    // Navigate to /settings and verify RustFS/S3 + svc-embed health summary & audit log
    await user.click(screen.getByRole("link", { name: /Settings & Audit/i }));
    expect(await screen.findByText("Server Settings & Audit Log")).toBeInTheDocument();
    expect(screen.getByText(/Object Storage \(RustFS \/ S3\)/i)).toBeInTheDocument();
    expect(screen.getByText(/Embed Service \(svc-embed\)/i)).toBeInTheDocument();
    expect(screen.getByText("repos.bulk_upsert")).toBeInTheDocument();

    // Save settings on Tab 1, verify banner, then switch to Tab 2 and ensure Tab 1 banner does NOT leak
    await user.click(document.getElementById("save-settings-btn")!);
    expect(await screen.findByText("Settings saved.")).toBeInTheDocument();

    // Switch to Discovery Sources tab and verify status, metadata, tooltip, Sync Now, and Edit sheet
    await user.click(screen.getByRole("tab", { name: /Discovery Sources \(1\)/i }));
    expect(await screen.findByText("acme-eng")).toBeInTheDocument();
    expect(screen.queryByText("Settings saved.")).not.toBeInTheDocument();
    expect(screen.getByText("https://ghe.acme.internal/api/v3")).toBeInTheDocument();
    expect(screen.getByText("webhook: GITHUB_WEBHOOK_SECRET")).toBeInTheDocument();
    expect(screen.getByText("index: on")).toBeInTheDocument();
    expect(screen.getByText(/next:\s*in 50m/i)).toBeInTheDocument();
    const regexEl = screen.getByText("+/^acme-eng// -/-deprecated$/");
    expect(regexEl).toHaveAttribute("title", "+/^acme-eng// -/-deprecated$/");
    expect(screen.getByText("14 found")).toBeInTheDocument();
    expect(screen.getByText("2 added")).toBeInTheDocument();
    expect(screen.getByText("1 disabled")).toBeInTheDocument();

    await user.click(document.getElementById("sync-discovery-3-btn")!);
    await waitFor(() => {
      expect(
        submitted.some(
          (s) =>
            s.route === "/settings" &&
            s.fields.intent === "sync_discovery_source" &&
            s.fields.source_id === "3",
        ),
      ).toBe(true);
    });

    // Open Edit Discovery Source sheet, clear include_regex, update interval, and save
    await user.click(document.getElementById("edit-discovery-3-btn")!);
    const editDialog = await screen.findByRole("dialog");
    expect(within(editDialog).getByText("Edit Discovery Source")).toBeInTheDocument();
    const includeInput = within(editDialog).getByLabelText("Include Regex (optional)");
    expect(includeInput).toHaveValue("^acme-eng/");
    await user.clear(includeInput);
    const intervalInput = within(editDialog).getByLabelText("Sync Interval (seconds)");
    await user.clear(intervalInput);
    await user.type(intervalInput, "1800");
    await user.click(within(editDialog).getByRole("button", { name: "Save Changes" }));
    await waitFor(() => {
      expect(
        submitted.some(
          (s) =>
            s.route === "/settings" &&
            s.fields.intent === "update_discovery_source" &&
            s.fields.source_id === "3" &&
            s.fields.include_regex === "" &&
            s.fields.sync_interval_seconds === "1800",
        ),
      ).toBe(true);
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    expect(await screen.findByText("Updated discovery source github:acme-eng.")).toBeInTheDocument();
  }, 15_000);

  it("renders GitHub App badge in repo table, exposes interactive 4-mode auth editor, and preserves legacy FormData fallback", async () => {
    const user = userEvent.setup();
    const submitted: Array<Record<string, string>> = [];
    const githubAppRepo: AdminRepoItem = {
      ...SAMPLE_REPOS[0]!,
      id: 9,
      slug: "acme/app-auth-repo",
      token_env: null,
      webhook_secret_env: "GITHUB_WEBHOOK_SECRET",
      github_app_id: 101,
      github_app_installation_id: 202,
      github_app_private_key_env: null,
      github_app_private_key_file: "/var/run/secrets/eidos-factory/github-app/private-key.pem",
      auth_mode: "github_app",
    };
    const profileRepo: AdminRepoItem = {
      ...SAMPLE_REPOS[0]!,
      id: 10,
      slug: "acme/profile-repo",
      token_env: null,
      credential_profile_id: 7,
      credential_profile_name: "acme-gh-app",
      credential_profile_auth_kind: "github_app",
      auth_mode: "profile",
    };

    const AppStub = createRoutesStub([
      {
        path: "/",
        Component: ConsoleLayout,
        HydrateFallback: () => null,
        loader: () => ({
          actor: "ops@acme",
          expiresAt: "2026-12-31T00:00:00Z",
          overview: SAMPLE_OVERVIEW,
          backendError: null,
        }),
        children: [
          {
            index: true,
            Component: ReposOverviewPage,
            HydrateFallback: () => null,
            loader: () => ({
              repos: [githubAppRepo, profileRepo],
              credentials: [
                {
                  id: 7,
                  name: "acme-gh-app",
                  forge: "github",
                  auth_kind: "github_app",
                  api_base_url: null,
                  token_env: null,
                  github_app_id: 500,
                  github_app_installation_id: 600,
                  github_app_private_key_env: "GH_APP_KEY",
                  github_app_private_key_file: null,
                  repos_count: 1,
                  discovery_sources_count: 0,
                  created_at: "2027-01-01T00:00:00Z",
                  updated_at: "2027-01-01T00:00:00Z",
                },
              ],
              total: 2,
              page: 1,
              pageSize: 50,
              filters: { q: "", forge: "", enabled: "" },
              settings: SAMPLE_SETTINGS,
              serverNowMs: Date.parse("2026-12-30T12:00:00Z"),
            }),
            action: async ({ request }) => {
              const fd = await request.formData();
              const fields: Record<string, string> = {};
              for (const [k, v] of fd.entries()) fields[k] = String(v);
              submitted.push(fields);
              return { ok: true, message: "Updated repository #9." };
            },
          },
        ],
      },
    ]);

    render(<AppStub initialEntries={["/"]} />);
    expect(await screen.findByText("acme/app-auth-repo")).toBeInTheDocument();
    expect(screen.getByText("GitHub App #101 (inst #202)")).toBeInTheDocument();
    expect(
      screen.getByText("key file: /var/run/secrets/eidos-factory/github-app/private-key.pem"),
    ).toBeInTheDocument();
    expect(screen.getByText("Profile: acme-gh-app (GitHub App)")).toBeInTheDocument();
    expect(screen.queryByText("token: —")).not.toBeInTheDocument();

    // Open edit drawer and verify 4-mode auth editor is pre-selected to inline github_app with existing refs
    await user.click(screen.getByRole("button", { name: "Edit repository acme/app-auth-repo" }));
    const editDialog = await screen.findByRole("dialog");
    const authSelect = within(editDialog).getByLabelText("Authentication Mode") as HTMLSelectElement;
    expect(authSelect.value).toBe("github_app");
    expect((within(editDialog).getByLabelText("GitHub App ID") as HTMLInputElement).value).toBe("101");
    expect((within(editDialog).getByLabelText("Installation ID") as HTMLInputElement).value).toBe("202");

    // Switch to reusable Credential Profile and save
    await user.selectOptions(authSelect, "profile");
    const profSelect = within(editDialog).getByLabelText("Credential Profile (github)") as HTMLSelectElement;
    await user.selectOptions(profSelect, "7");
    await user.click(within(editDialog).getByRole("button", { name: "Save Repository" }));
    await waitFor(() => {
      expect(submitted).toHaveLength(1);
    });
    expect(submitted[0]?.intent).toBe("save_repo");
    expect(submitted[0]?.repo_id).toBe("9");
    expect(submitted[0]?.auth_mode).toBe("profile");
    expect(submitted[0]?.credential_profile_id).toBe("7");

    // Server action clears conflicting inline fields when auth_mode='profile'
    await withAdminCookie(async (cookie) => {
      let patchBody: Record<string, unknown> | null = null;
      vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
        if (String(input).includes("/v1/admin/repos/9") && init?.method === "PATCH") {
          patchBody = JSON.parse(String(init.body)) as Record<string, unknown>;
          return Response.json(profileRepo);
        }
        return Response.json({});
      });
      const fd = new FormData();
      fd.set("intent", "save_repo");
      fd.set("repo_id", "9");
      fd.set("forge", "github");
      fd.set("default_branch", "main");
      fd.set("auth_mode", "profile");
      fd.set("credential_profile_id", "7");
      fd.set("enabled", "on");
      fd.set("index_enabled", "on");
      const res = await reposAction({
        request: new Request("http://console.local/", {
          method: "POST",
          headers: { Cookie: cookie, Origin: "http://console.local" },
          body: fd,
        }),
        params: {},
        context: {},
      } as never);
      expect(res).toMatchObject({ ok: true });
      expect(patchBody).toMatchObject({
        credential_profile_id: 7,
        token_env: null,
        github_app_id: null,
        github_app_installation_id: null,
        github_app_private_key_env: null,
        github_app_private_key_file: null,
      });
    });

    // Legacy FormData callers omitting auth_mode still omit token_env from upstream PATCH JSON
    await withAdminCookie(async (cookie) => {
      let patchBody: Record<string, unknown> | null = null;
      vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
        if (String(input).includes("/v1/admin/repos/9") && init?.method === "PATCH") {
          patchBody = JSON.parse(String(init.body)) as Record<string, unknown>;
          return Response.json(githubAppRepo);
        }
        return Response.json({});
      });
      const fd = new FormData();
      fd.set("intent", "save_repo");
      fd.set("repo_id", "9");
      fd.set("forge", "github");
      fd.set("default_branch", "main");
      fd.set("enabled", "on");
      fd.set("index_enabled", "on");
      const res = await reposAction({
        request: new Request("http://console.local/", {
          method: "POST",
          headers: { Cookie: cookie, Origin: "http://console.local" },
          body: fd,
        }),
        params: {},
        context: {},
      } as never);
      expect(res).toMatchObject({ ok: true });
      expect(patchBody).not.toBeNull();
      expect("token_env" in (patchBody ?? {})).toBe(false);
    });
  });

  it("renders /login with fail-closed alert when CONSOLE_SESSION_SECRET is unconfigured", async () => {
    const LoginStub = createRoutesStub([
      {
        path: "/login",
        Component: LoginPage,
        HydrateFallback: () => null,
        loader: () => ({ next: "/", secretConfigured: false }),
      },
    ]);
    render(<LoginStub initialEntries={["/login"]} />);
    expect(await screen.findByText(/Fail-Closed:/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Sign In/i })).toBeDisabled();
  });

  it("test_portal_open_proxy_isolation_and_ui_controls", async () => {
    // INV-WEB-CONSOLE-PORTAL-PROXY-ISOLATION
    const cookieHeader = createSessionCookie(
      { token: TEST_ADMIN_TOKEN, actor: "ops-portal" },
      { CONSOLE_SESSION_SECRET: VALID_SECRET },
    ).split(";")[0]!;
    const sampleTicket = "v1.eyJ2IjoxLCJyIjoxfQ.dGVzdHNpZ25hdHVyZQ";

    const origFetch = globalThis.fetch;
    const origSecret = process.env.CONSOLE_SESSION_SECRET;
    const origApiUrl = process.env.API_INDEX_URL;
    const origPublicOrigin = process.env.CONSOLE_PUBLIC_ORIGIN;
    const origCookieSecure = process.env.CONSOLE_COOKIE_SECURE;
    process.env.CONSOLE_SESSION_SECRET = VALID_SECRET;
    process.env.API_INDEX_URL = "http://api-index.test:8081";
    delete process.env.CONSOLE_PUBLIC_ORIGIN;
    delete process.env.CONSOLE_COOKIE_SECURE;

    const capturedCalls: Array<{ url: string; headers: Headers }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const headers = new Headers(init?.headers);
        capturedCalls.push({ url, headers });

        if (url.endsWith("/v1/repos/1/portal/ticket")) {
          return new Response(
            JSON.stringify({
              ticket: sampleTicket,
              repo_id: 1,
              commit_sha: "abcdef1234567890abcdef1234567890abcdef12",
              portal_prefix: "portals/repo-1/abcdef1234567890abcdef1234567890abcdef12",
              expires_at: "2027-01-01T18:00:00Z",
              portal_path: `/v1/portal/${sampleTicket}/`,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.endsWith(`/v1/portal/${sampleTicket}/`)) {
          return new Response("<!doctype html><html>Portal</html>", {
            status: 200,
            headers: {
              "Content-Type": "text/html; charset=utf-8",
              "Set-Cookie": "evil=1; Path=/",
              "Content-Security-Policy": "default-src *",
            },
          });
        }
        if (url.endsWith(`/v1/portal/${sampleTicket}/assets/portal-a09faa7e733a.js`)) {
          return new Response("console.log('ok');", {
            status: 200,
            headers: {
              "Content-Type": "text/javascript; charset=utf-8",
              "Content-Length": "18",
              "Cache-Control": "private, max-age=31536000, immutable",
              "Cross-Origin-Resource-Policy": "cross-origin",
              "Access-Control-Allow-Origin": "*",
            },
          });
        }
        if (url.endsWith(`/v1/portal/${sampleTicket}/assets/compressed-a09faa7e733a.js`)) {
          return new Response("console.log('decompressed-longer-payload');", {
            status: 200,
            headers: {
              "Content-Type": "text/javascript; charset=utf-8",
              "Content-Encoding": "gzip",
              "Content-Length": "12",
              "Cache-Control": "private, max-age=31536000, immutable",
            },
          });
        }
        if (url.endsWith(`/v1/portal/${sampleTicket}/favicon.svg`)) {
          return new Response("<svg xmlns='http://www.w3.org/2000/svg' onload='alert(1)'></svg>", {
            status: 200,
            headers: {
              "Content-Type": "image/svg+xml",
              "Cache-Control": "private, no-store",
              "Content-Security-Policy": "default-src *",
            },
          });
        }
        return new Response("not found", { status: 404 });
      }),
    );

    const makeArgs = (
      url: string,
      params: Record<string, string | undefined>,
      pattern: string,
      init?: RequestInit,
    ) => ({
      request: new Request(url, init),
      params,
      context: {} as never,
      url: new URL(url),
      pattern,
    });

    try {
      // 1. /repos/:repoId/portal requires admin session, rejects invalid repoId with nosniff 400, and redirects cleanly
      await expect(
        repoPortalOpenLoader(makeArgs("http://console.test:3000/repos/1/portal", { repoId: "1" }, "/repos/:repoId/portal")),
      ).rejects.toSatisfy((res: unknown) => res instanceof Response && res.status === 302);

      const badRepoIdResp = await repoPortalOpenLoader(
        makeArgs("http://console.test:3000/repos/abc/portal", { repoId: "abc" }, "/repos/:repoId/portal", {
          headers: { Cookie: cookieHeader },
        }),
      );
      expect(badRepoIdResp.status).toBe(400);
      expect(badRepoIdResp.headers.get("X-Content-Type-Options")).toBe("nosniff");
      expect(badRepoIdResp.headers.get("Referrer-Policy")).toBe("no-referrer");
      expect(badRepoIdResp.headers.get("Cache-Control")).toBe("no-store");

      const openResp = await repoPortalOpenLoader(
        makeArgs("http://console.test:3000/repos/1/portal", { repoId: "1" }, "/repos/:repoId/portal", {
          headers: { Cookie: cookieHeader },
        }),
      );
      expect(openResp.status).toBe(302);
      expect(openResp.headers.get("Location")).toBe(`/portal/${sampleTicket}/`);
      expect(openResp.headers.get("Location")).not.toContain(TEST_ADMIN_TOKEN);
      expect(openResp.headers.get("Cache-Control")).toBe("no-store");
      expect(openResp.headers.get("Referrer-Policy")).toBe("no-referrer");
      expect(openResp.headers.get("X-Content-Type-Options")).toBe("nosniff");

      // Exported action() handlers return 405 with defensive headers on both portal-proxy and repo-portal-open
      for (const actionFn of [portalProxyAction, repoPortalOpenAction]) {
        const action405 = await actionFn();
        expect(action405.status).toBe(405);
        expect(action405.headers.get("X-Content-Type-Options")).toBe("nosniff");
        expect(action405.headers.get("Referrer-Policy")).toBe("no-referrer");
        expect(action405.headers.get("Cache-Control")).toBe("no-store");
        expect(action405.headers.get("Allow")).toBe("GET, HEAD");
      }

      // 2. Cookie-free /portal/:ticket/* proxy strips Cookie/Authorization upstream and Set-Cookie downstream
      capturedCalls.length = 0;
      const htmlResp = await portalProxyLoader(
        makeArgs(
          `http://console.test:3000/portal/${sampleTicket}/`,
          { ticket: sampleTicket, "*": "" },
          "/portal/:ticket/*",
          { headers: { Cookie: cookieHeader, Authorization: `Bearer ${TEST_ADMIN_TOKEN}` } },
        ),
      );
      expect(htmlResp.status).toBe(200);
      expect(htmlResp.headers.get("Set-Cookie")).toBeNull();
      expect(htmlResp.headers.get("X-Content-Type-Options")).toBe("nosniff");
      expect(htmlResp.headers.get("Referrer-Policy")).toBe("no-referrer");
      expect(htmlResp.headers.get("X-Frame-Options")).toBe("DENY");
      const csp = htmlResp.headers.get("Content-Security-Policy") ?? "";
      expect(csp).toContain("sandbox allow-scripts;");
      expect(csp).not.toContain("allow-same-origin");
      expect(csp).not.toContain("allow-forms");
      expect(csp).not.toContain("allow-top-navigation");
      expect(csp).not.toContain("allow-popups");
      expect(csp).toContain("http://console.test:3000");
      expect(capturedCalls[0]!.headers.get("cookie")).toBeNull();
      expect(capturedCalls[0]!.headers.get("authorization")).toBeNull();

      // M8: X-Forwarded-Proto/Host ignored by default unless CONSOLE_TRUST_PROXY_HEADERS=true
      const untrustedFwdResp = await portalProxyLoader(
        makeArgs(
          `http://web-console:3000/portal/${sampleTicket}/`,
          { ticket: sampleTicket, "*": "" },
          "/portal/:ticket/*",
          {
            headers: {
              "X-Forwarded-Proto": "https",
              "X-Forwarded-Host": "spoofed.acme.example",
            },
          },
        ),
      );
      expect(untrustedFwdResp.status).toBe(200);
      const untrustedFwdCsp = untrustedFwdResp.headers.get("Content-Security-Policy") ?? "";
      expect(untrustedFwdCsp).toContain("script-src 'unsafe-inline' http://web-console:3000;");
      expect(untrustedFwdCsp).not.toContain("spoofed.acme.example");

      // Reverse-proxy / TLS-termination HTTPS CSP origin derivation when CONSOLE_TRUST_PROXY_HEADERS=true
      process.env.CONSOLE_TRUST_PROXY_HEADERS = "true";
      const fwdHttpsResp = await portalProxyLoader(
        makeArgs(
          `http://web-console:3000/portal/${sampleTicket}/`,
          { ticket: sampleTicket, "*": "" },
          "/portal/:ticket/*",
          {
            headers: {
              "X-Forwarded-Proto": "https",
              "X-Forwarded-Host": "console.acme.example",
            },
          },
        ),
      );
      expect(fwdHttpsResp.status).toBe(200);
      const fwdHttpsCsp = fwdHttpsResp.headers.get("Content-Security-Policy") ?? "";
      expect(fwdHttpsCsp).toContain("script-src 'unsafe-inline' https://console.acme.example;");
      expect(fwdHttpsCsp).toContain("style-src 'unsafe-inline' https://console.acme.example;");
      expect(fwdHttpsCsp).toContain("connect-src https://console.acme.example;");
      expect(fwdHttpsCsp).not.toContain("http://web-console:3000");
      delete process.env.CONSOLE_TRUST_PROXY_HEADERS;

      // CONSOLE_COOKIE_SECURE=true upgrades scheme to https: even without X-Forwarded-Proto
      process.env.CONSOLE_COOKIE_SECURE = "true";
      const cookieSecureResp = await portalProxyLoader(
        makeArgs(
          `http://console.acme.example/portal/${sampleTicket}/`,
          { ticket: sampleTicket, "*": "" },
          "/portal/:ticket/*",
        ),
      );
      const cookieSecureCsp = cookieSecureResp.headers.get("Content-Security-Policy") ?? "";
      expect(cookieSecureCsp).toContain("script-src 'unsafe-inline' https://console.acme.example;");
      expect(cookieSecureCsp).toContain("connect-src https://console.acme.example;");
      delete process.env.CONSOLE_COOKIE_SECURE;

      // CONSOLE_PUBLIC_ORIGIN takes precedence over internal request host and forwarded headers
      process.env.CONSOLE_PUBLIC_ORIGIN = "https://portal.acme.example";
      process.env.CONSOLE_TRUST_PROXY_HEADERS = "true";
      const publicOriginResp = await portalProxyLoader(
        makeArgs(
          `http://web-console:3000/portal/${sampleTicket}/`,
          { ticket: sampleTicket, "*": "" },
          "/portal/:ticket/*",
          { headers: { "X-Forwarded-Host": "spoofed.internal" } },
        ),
      );
      const publicOriginCsp = publicOriginResp.headers.get("Content-Security-Policy") ?? "";
      expect(publicOriginCsp).toContain("script-src 'unsafe-inline' https://portal.acme.example;");
      expect(publicOriginCsp).toContain("connect-src https://portal.acme.example;");
      expect(publicOriginCsp).not.toContain("spoofed.internal");
      delete process.env.CONSOLE_PUBLIC_ORIGIN;
      delete process.env.CONSOLE_TRUST_PROXY_HEADERS;

      // Host-header injection in X-Forwarded-Host fails closed to origin-less CSP when proxy headers trusted
      expect(
        resolvePortalProxyOrigin(
          new Request("http://web-console:3000/portal/v1.a.b/", {
            headers: {
              "X-Forwarded-Proto": "https",
              "X-Forwarded-Host": "evil.example; script-src *",
            },
          }),
          { CONSOLE_TRUST_PROXY_HEADERS: "true" },
        ),
      ).toBeNull();
      expect(
        resolvePortalProxyOrigin(
          new Request("http://web-console:3000/portal/v1.a.b/", {
            headers: { "X-Forwarded-Proto": "https", Host: "console.host.example" },
          }),
          { CONSOLE_TRUST_PROXY_HEADERS: "true" },
        ),
      ).toBe("https://console.host.example");

      // Hashed asset keeps immutable Cache-Control and Content-Length when uncompressed
      const assetResp = await portalProxyLoader(
        makeArgs(
          `http://console.test:3000/portal/${sampleTicket}/assets/portal-a09faa7e733a.js`,
          { ticket: sampleTicket, "*": "assets/portal-a09faa7e733a.js" },
          "/portal/:ticket/*",
        ),
      );
      expect(assetResp.status).toBe(200);
      expect(assetResp.headers.get("Cache-Control")).toBe("private, max-age=31536000, immutable");
      expect(assetResp.headers.get("Content-Length")).toBe("18");

      // Compressed upstream (Content-Encoding present) drops Content-Length to prevent ERR_CONTENT_LENGTH_MISMATCH
      const compressedResp = await portalProxyLoader(
        makeArgs(
          `http://console.test:3000/portal/${sampleTicket}/assets/compressed-a09faa7e733a.js`,
          { ticket: sampleTicket, "*": "assets/compressed-a09faa7e733a.js" },
          "/portal/:ticket/*",
        ),
      );
      expect(compressedResp.status).toBe(200);
      expect(compressedResp.headers.get("Content-Length")).toBeNull();
      expect(compressedResp.headers.get("Content-Encoding")).toBeNull();

      // SVG responses enforce strict sandbox CSP (no allow-scripts or allow-same-origin) and X-Frame-Options: DENY
      const svgResp = await portalProxyLoader(
        makeArgs(
          `http://console.test:3000/portal/${sampleTicket}/favicon.svg`,
          { ticket: sampleTicket, "*": "favicon.svg" },
          "/portal/:ticket/*",
        ),
      );
      expect(svgResp.status).toBe(200);
      expect(svgResp.headers.get("X-Content-Type-Options")).toBe("nosniff");
      expect(svgResp.headers.get("X-Frame-Options")).toBe("DENY");
      const svgCsp = svgResp.headers.get("Content-Security-Policy") ?? "";
      expect(svgCsp).toBe(
        "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'; frame-ancestors 'none'",
      );
      expect(svgCsp).not.toContain("allow-scripts");
      expect(svgCsp).not.toContain("allow-same-origin");

      // Root redirect adds trailing slash; bad method, invalid ticket, and traversal are rejected
      const redirRoot = await portalProxyLoader(
        makeArgs(`http://console.test:3000/portal/${sampleTicket}`, { ticket: sampleTicket }, "/portal/:ticket"),
      );
      expect(redirRoot.status).toBe(302);
      expect(redirRoot.headers.get("Location")).toBe(`/portal/${sampleTicket}/`);

      const methodResp = await portalProxyLoader(
        makeArgs(
          `http://console.test:3000/portal/${sampleTicket}/`,
          { ticket: sampleTicket, "*": "" },
          "/portal/:ticket/*",
          { method: "POST" },
        ),
      );
      expect(methodResp.status).toBe(405);

      const badTicketResp = await portalProxyLoader(
        makeArgs("http://console.test:3000/portal/invalid/", { ticket: "invalid", "*": "" }, "/portal/:ticket/*"),
      );
      expect(badTicketResp.status).toBe(401);

      for (const [badReqUrl, splat] of [
        [`http://console.test:3000/portal/${sampleTicket}/%2e%2e/secret`, ""],
        [`http://console.test:3000/portal/${sampleTicket}/assets%5cevil.js`, ""],
        [`http://console.test:3000/portal/${sampleTicket}/.env`, ".env"],
      ] as const) {
        const badResp = await portalProxyLoader(
          makeArgs(badReqUrl, { ticket: sampleTicket, "*": splat }, "/portal/:ticket/*"),
        );
        expect(badResp.status).toBe(400);
      }

      // 3. Repos UI shows Open Portal link for repo #1, portal_warning for repo #2, portal paused (NOT pending) for disabled repo #3, and Settings portal toggle
      const warnRepos: AdminRepoItem[] = [
        SAMPLE_REPOS[0]!,
        {
          ...SAMPLE_REPOS[1]!,
          portal_enabled: true,
          latest_snapshot: {
            ...SAMPLE_REPOS[0]!.latest_snapshot!,
            id: 12,
            repo_id: 2,
            portal_prefix: null,
            portal_built_at: null,
            portal_warning: "portal build failed (exit 2): syntax error",
          },
        },
        {
          ...SAMPLE_REPOS[1]!,
          id: 3,
          slug: "acme/archived",
          enabled: false,
          portal_enabled: true,
          latest_snapshot: {
            ...SAMPLE_REPOS[0]!.latest_snapshot!,
            id: 13,
            repo_id: 3,
            portal_prefix: "portals/repo-3/abcdef1234567890abcdef1234567890abcdef12",
            portal_built_at: "2026-12-30T11:55:00Z",
            portal_warning: null,
          },
        },
      ];
      const PortalUiStub = createRoutesStub([
        {
          path: "/",
          Component: ConsoleLayout,
          HydrateFallback: () => null,
          loader: () => ({
            session: { actor: "ops-portal", expiresAt: "2027-01-01T18:00:00Z" },
            overview: SAMPLE_OVERVIEW,
            overviewError: null,
          }),
          children: [
            {
              index: true,
              Component: ReposOverviewPage,
              HydrateFallback: () => null,
              loader: () => ({
                repos: warnRepos,
                total: warnRepos.length,
                page: 1,
                pageSize: 50,
                filters: { q: "", forge: "", enabled: "" },
                settings: SAMPLE_SETTINGS,
                serverNowMs: Date.parse("2026-12-30T12:00:00Z"),
              }),
            },
            {
              path: "settings",
              Component: ServerSettingsPage,
              HydrateFallback: () => null,
              loader: () => ({
                settings: SAMPLE_SETTINGS,
                audit: [],
                auditTotal: 0,
                page: 1,
                pageSize: 50,
                filters: { actor: "", action: "", targetType: "" },
                serverNowMs: Date.parse("2026-12-30T12:00:00Z"),
              }),
            },
          ],
        },
      ]);
      const user = userEvent.setup();
      render(<PortalUiStub initialEntries={["/"]} />);
      const openLink = await screen.findByRole("link", { name: /Open Portal/i });
      expect(openLink).toHaveAttribute("href", "/repos/1/portal");
      expect(openLink).toHaveAttribute("target", "_blank");
      expect(openLink).toHaveAttribute("rel", "noopener noreferrer");
      expect(screen.getAllByRole("link", { name: /Open Portal/i })).toHaveLength(1);
      expect(screen.getByText("portal build failed (exit 2): syntax error")).toBeInTheDocument();
      // Disabled repo #3 displays "portal paused" instead of misleading "portal pending"
      expect(screen.getByText("portal paused")).toBeInTheDocument();
      expect(screen.getAllByText("portal pending")).toHaveLength(1);

      await user.click(screen.getByRole("link", { name: /Settings & Audit/i }));
      const portalToggle = await screen.findByLabelText(/Enable Eidos Living Portal Hosting/i);
      expect(portalToggle).toBeChecked();
    } finally {
      globalThis.fetch = origFetch;
      if (origSecret === undefined) delete process.env.CONSOLE_SESSION_SECRET;
      else process.env.CONSOLE_SESSION_SECRET = origSecret;
      if (origApiUrl === undefined) delete process.env.API_INDEX_URL;
      else process.env.API_INDEX_URL = origApiUrl;
      if (origPublicOrigin === undefined) delete process.env.CONSOLE_PUBLIC_ORIGIN;
      else process.env.CONSOLE_PUBLIC_ORIGIN = origPublicOrigin;
      if (origCookieSecure === undefined) delete process.env.CONSOLE_COOKIE_SECURE;
      else process.env.CONSOLE_COOKIE_SECURE = origCookieSecure;
    }
  });

  it("renders tracked_branches and per-branch snapshots with independent branch rebuild triggers", async () => {
    const user = userEvent.setup();
    const submitted: Array<Record<string, string>> = [];
    const readForm = async (request: Request) => {
      const fd = await request.formData();
      const out: Record<string, string> = {};
      for (const [k, v] of fd.entries()) out[k] = String(v);
      return out;
    };

    const multiRepo: AdminRepoItem = {
      ...SAMPLE_REPOS[0]!,
      tracked_branches: ["main", "release/*"],
      branch_snapshots: [
        SAMPLE_REPOS[0]!.latest_snapshot!,
        {
          ...SAMPLE_REPOS[0]!.latest_snapshot!,
          id: 12,
          branch: "release/2.x",
          commit_sha: "fedcba9876543210fedcba9876543210fedcba98",
        },
      ],
    };

    const MultiStub = createRoutesStub([
      {
        path: "/",
        Component: ConsoleLayout,
        HydrateFallback: () => null,
        loader: () => ({ actor: "ops@acme", overview: SAMPLE_OVERVIEW }),
        children: [
          {
            index: true,
            Component: ReposOverviewPage,
            loader: () => ({
              repos: [multiRepo],
              total: 1,
              page: 1,
              pageSize: 50,
              filters: { q: "", forge: "", enabled: "" },
              settings: SAMPLE_SETTINGS,
              serverNowMs: Date.parse("2026-12-30T12:00:00Z"),
            }),
            action: async ({ request }) => {
              submitted.push(await readForm(request));
              return { ok: true, message: "Queued branch rebuild." };
            },
          },
        ],
      },
    ]);

    render(<MultiStub initialEntries={["/"]} />);
    expect(await screen.findByText(/tracks: main, release\/\*/i)).toBeInTheDocument();
    expect(screen.getByText("release/2.x")).toBeInTheDocument();
    expect(screen.getByText("fedcba98")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Rebuild acme/payments branch release/2.x" }));
    await waitFor(() => {
      expect(
        submitted.some(
          (s) =>
            s.intent === "rebuild_repo" && s.repo_id === "1" && s.branch === "release/2.x",
        ),
      ).toBe(true);
    });
  });

  it("surfaces multi-branch active_jobs, disables active branch rebuilds, shows snap count on non-default row, auto-syncs single-branch editor, and validates rebuild branch", async () => {
    const user = userEvent.setup();

    // 1. Server action rejects invalid / non-ASCII branch on rebuild_repo with 400 before calling API
    await withAdminCookie(async (cookie) => {
      const badRebuildFd = new FormData();
      badRebuildFd.set("intent", "rebuild_repo");
      badRebuildFd.set("repo_id", "1");
      badRebuildFd.set("branch", "brücke");
      const badRebuildRes = (await reposAction({
        request: new Request("http://console.local/", {
          method: "POST",
          headers: { Cookie: cookie, Origin: "http://console.local" },
          body: badRebuildFd,
        }),
        params: {},
        context: {},
      } as never)) as Response;
      expect(badRebuildRes.status).toBe(400);
    });

    // 2. UI renders all active_jobs badges (running + queued with branch names), disables only active branch buttons,
    //    renders N snaps on idx === 0 even when default_branch has no snapshot, and auto-syncs RepoEditorSheet default_branch
    const activeRelJob: IndexJobRecord = {
      ...SAMPLE_REPOS[1]!.active_job!,
      id: 71,
      repo_id: 1,
      repo_slug: "acme/payments",
      branch: "release/2.x",
      status: "running",
    };
    const queuedHotfixJob: IndexJobRecord = {
      ...activeRelJob,
      id: 72,
      branch: "hotfix/1",
      status: "queued",
      worker_id: null,
      started_at: null,
    };
    const nonDefaultSnapRepo: AdminRepoItem = {
      ...SAMPLE_REPOS[0]!,
      default_branch: "main",
      tracked_branches: ["main"],
      snapshot_count: 3,
      latest_snapshot: null,
      branch_snapshots: [
        {
          ...SAMPLE_REPOS[0]!.latest_snapshot!,
          id: 21,
          branch: "release/2.x",
          commit_sha: "1111222233334444555566667777888899990000",
        },
        {
          ...SAMPLE_REPOS[0]!.latest_snapshot!,
          id: 22,
          branch: "release/3.x",
          commit_sha: "aaaabbbbccccddddeeeeffff0000111122223333",
        },
      ],
      active_job: activeRelJob,
      active_jobs: [activeRelJob, queuedHotfixJob],
    };

    const submitted: Array<Record<string, string>> = [];
    const ActiveStub = createRoutesStub([
      {
        path: "/",
        Component: ConsoleLayout,
        HydrateFallback: () => null,
        loader: () => ({ actor: "ops@acme", overview: SAMPLE_OVERVIEW }),
        children: [
          {
            index: true,
            Component: ReposOverviewPage,
            loader: () => ({
              repos: [nonDefaultSnapRepo],
              total: 1,
              page: 1,
              pageSize: 50,
              filters: { q: "", forge: "", enabled: "" },
              settings: SAMPLE_SETTINGS,
              serverNowMs: Date.parse("2026-12-30T12:00:00Z"),
            }),
            action: async ({ request }) => {
              const fd = await request.formData();
              const fields: Record<string, string> = {};
              for (const [k, v] of fd.entries()) fields[k] = String(v);
              submitted.push(fields);
              return { ok: true, message: "Saved." };
            },
          },
        ],
      },
    ]);

    render(<ActiveStub initialEntries={["/"]} />);
    expect(await screen.findByText("3 snaps")).toBeInTheDocument();
    expect(screen.getByText("building")).toBeInTheDocument();
    expect(screen.getByText("queued hotfix/1")).toBeInTheDocument();

    // release/2.x has an active running job -> its per-branch rebuild button MUST be disabled
    expect(
      screen.getByRole("button", { name: "Rebuild acme/payments branch release/2.x" }),
    ).toBeDisabled();
    // release/3.x has NO active job -> its per-branch rebuild button MUST remain enabled!
    expect(
      screen.getByRole("button", { name: "Rebuild acme/payments branch release/3.x" }),
    ).toBeEnabled();

    // Edit single-branch repo: changing Default Branch from main -> trunk auto-syncs Tracked Branches!
    await user.click(screen.getByRole("button", { name: "Edit repository acme/payments" }));
    const editDialog = await screen.findByRole("dialog");
    const defaultBranchInput = within(editDialog).getByLabelText("Default Branch");
    const trackedBranchesInput = within(editDialog).getByLabelText(
      "Tracked Branches & Glob Patterns",
    );
    expect(trackedBranchesInput).toHaveValue("main");
    await user.clear(defaultBranchInput);
    await user.type(defaultBranchInput, "trunk");
    expect(trackedBranchesInput).toHaveValue("trunk");
    await user.click(within(editDialog).getByRole("button", { name: "Save Repository" }));
    await waitFor(() => {
      expect(
        submitted.some(
          (s) =>
            s.intent === "save_repo" &&
            s.default_branch === "trunk" &&
            s.tracked_branches === "trunk",
        ),
      ).toBe(true);
    });
  });

  it("manages reusable forge credential profiles on /settings?tab=credentials, surfaces 409 delete conflict, and links discovery webhook_token_env", async () => {
    const sampleCred = {
      id: 7,
      name: "acme-gh-app",
      forge: "github" as const,
      auth_kind: "github_app" as const,
      api_base_url: "https://api.github.com",
      token_env: null,
      github_app_id: 101,
      github_app_installation_id: 202,
      github_app_private_key_env: "GH_APP_KEY",
      github_app_private_key_file: null,
      repos_count: 2,
      discovery_sources_count: 1,
      created_at: "2027-01-01T00:00:00Z",
      updated_at: "2027-01-01T00:00:00Z",
    };

    await withAdminCookie(async (cookie) => {
      const seenBodies: Array<{ url: string; method: string; body: unknown }> = [];
      vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        const body = init?.body ? JSON.parse(String(init.body)) : null;
        seenBodies.push({ url, method, body });
        if (url.includes("/v1/admin/credentials/7") && method === "DELETE") {
          return Response.json(
            { error: "Credential profile 7 is in use by 2 repo(s) and 1 discovery source(s)." },
            { status: 409 },
          );
        }
        if (url.includes("/v1/admin/credentials/7") && method === "PATCH") {
          return Response.json({ ...sampleCred, name: "acme-gh-app-v2" });
        }
        if (url.includes("/v1/admin/credentials") && method === "POST") {
          return Response.json(sampleCred, { status: 201 });
        }
        if (url.includes("/v1/admin/credentials")) {
          return Response.json({ items: [sampleCred], total: 1, limit: 200, offset: 0 });
        }
        if (url.includes("/v1/admin/discovery-sources") && method === "POST") {
          return Response.json({
            ...SAMPLE_DISCOVERY_SOURCE,
            token_env: null,
            credential_profile_id: 7,
            credential_profile_name: "acme-gh-app",
            webhook_token_env: "GH_WH_TOKEN",
            auth_mode: "profile",
          });
        }
        if (url.includes("/v1/admin/discovery-sources")) {
          return Response.json({ items: [], total: 0 });
        }
        if (url.includes("/v1/admin/settings")) {
          return Response.json(SAMPLE_SETTINGS);
        }
        if (url.includes("/v1/admin/overview")) {
          return Response.json(SAMPLE_OVERVIEW);
        }
        return Response.json({ items: [], total: 0 });
      });

      const loaded = await settingsLoader({
        request: new Request("http://console.local/settings?tab=credentials", {
          headers: { Cookie: cookie },
        }),
        params: {},
        context: {},
      } as never);
      expect(loaded.credentials).toHaveLength(1);
      expect(loaded.credentials[0]?.name).toBe("acme-gh-app");

      // create_credential (GitHub App env)
      const createFd = new FormData();
      createFd.set("intent", "create_credential");
      createFd.set("name", "acme-gh-app");
      createFd.set("forge", "github");
      createFd.set("auth_kind", "github_app");
      createFd.set("api_base_url", "https://api.github.com");
      createFd.set("github_app_id", "101");
      createFd.set("github_app_installation_id", "202");
      createFd.set("key_source_kind", "env");
      createFd.set("github_app_private_key_env", "GH_APP_KEY");
      expect(
        await settingsAction({
          request: new Request("http://console.local/settings", {
            method: "POST",
            headers: { Cookie: cookie, Origin: "http://console.local" },
            body: createFd,
          }),
          params: {},
          context: {},
        } as never),
      ).toMatchObject({ ok: true, intent: "create_credential" });

      // delete_credential returns 409 conflict cleanly without throwing
      const delFd = new FormData();
      delFd.set("intent", "delete_credential");
      delFd.set("credential_id", "7");
      const delRes = (await settingsAction({
        request: new Request("http://console.local/settings", {
          method: "POST",
          headers: { Cookie: cookie, Origin: "http://console.local" },
          body: delFd,
        }),
        params: {},
        context: {},
      } as never)) as Response;
      expect(delRes.status).toBe(409);

      // create_discovery_source with profile + webhook_token_env clears inline token_env
      const discFd = new FormData();
      discFd.set("intent", "create_discovery_source");
      discFd.set("forge", "github");
      discFd.set("org_or_group", "acme-eng");
      discFd.set("auth_mode", "profile");
      discFd.set("credential_profile_id", "7");
      discFd.set("webhook_token_env", "GH_WH_TOKEN");
      discFd.set("webhook_secret_env", "GITHUB_WEBHOOK_SECRET");
      discFd.set("sync_interval_seconds", "3600");
      expect(
        await settingsAction({
          request: new Request("http://console.local/settings", {
            method: "POST",
            headers: { Cookie: cookie, Origin: "http://console.local" },
            body: discFd,
          }),
          params: {},
          context: {},
        } as never),
      ).toMatchObject({ ok: true, intent: "create_discovery_source" });
      const discPost = seenBodies.find(
        (b) => b.url.includes("/v1/admin/discovery-sources") && b.method === "POST",
      );
      expect(discPost?.body).toMatchObject({
        credential_profile_id: 7,
        token_env: null,
        webhook_token_env: "GH_WH_TOKEN",
      });
    });

    // Render /settings?tab=credentials and assert profile row & usage counts appear
    const Stub = createRoutesStub([
      {
        path: "/",
        Component: ConsoleLayout,
        HydrateFallback: () => null,
        loader: () => ({
          actor: "ops@acme",
          expiresAt: "2026-12-31T00:00:00Z",
          overview: SAMPLE_OVERVIEW,
          backendError: null,
        }),
        children: [
          {
            path: "settings",
            Component: ServerSettingsPage,
            HydrateFallback: () => null,
            loader: () => ({
              settings: SAMPLE_SETTINGS,
              overview: SAMPLE_OVERVIEW,
              audit: [],
              auditTotal: 0,
              page: 1,
              pageSize: 50,
              filters: { actor: "", action: "", target_type: "" },
              credentials: [sampleCred],
              credentialsTotal: 1,
              discoverySources: [
                {
                  ...SAMPLE_DISCOVERY_SOURCE,
                  token_env: null,
                  credential_profile_id: 7,
                  credential_profile_name: "acme-gh-app",
                  credential_profile_auth_kind: "github_app" as const,
                  webhook_token_env: "GH_WH_TOKEN",
                  auth_mode: "profile" as const,
                },
              ],
              discoveryTotal: 1,
              serverNowMs: Date.parse("2027-01-01T00:00:00Z"),
            }),
          },
        ],
      },
    ]);
    render(<Stub initialEntries={["/settings?tab=credentials"]} />);
    const credNameCell = await screen.findByText("acme-gh-app");
    expect(credNameCell).toBeInTheDocument();
    const credRow = credNameCell.closest("tr");
    expect(credRow).not.toBeNull();
    expect(within(credRow!).getByText(/2 repos/i)).toBeInTheDocument();
    expect(within(credRow!).getByText(/1 source/i)).toBeInTheDocument();
  });

  it("surfaces listCredentials errors on /settings?tab=credentials and renders fallback options when profile is absent", async () => {
    const user = userEvent.setup();
    await withAdminCookie(async (cookie) => {
      const seenUrls: string[] = [];
      vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
        const url = String(input);
        seenUrls.push(url);
        if (url.includes("/v1/admin/credentials")) {
          return Response.json({ error: "backend credentials unavailable" }, { status: 500 });
        }
        if (url.includes("/v1/admin/discovery-sources")) {
          return Response.json({ items: [], total: 0 });
        }
        if (url.includes("/v1/admin/settings")) {
          return Response.json(SAMPLE_SETTINGS);
        }
        if (url.includes("/v1/admin/overview")) {
          return Response.json(SAMPLE_OVERVIEW);
        }
        return Response.json({ items: [], total: 0 });
      });

      const loaded = await settingsLoader({
        request: new Request("http://console.local/settings?tab=credentials", {
          headers: { Cookie: cookie },
        }),
        params: {},
        context: {},
      } as never);
      expect(loaded.credentials).toEqual([]);
      expect(loaded.credentialsError).toContain("backend credentials unavailable");
      expect(seenUrls.some((u) => u.includes("/v1/admin/credentials") && u.includes("limit=500"))).toBe(true);
    });

    const SettingsErrStub = createRoutesStub([
      {
        path: "/",
        Component: ConsoleLayout,
        HydrateFallback: () => null,
        loader: () => ({
          actor: "ops@acme",
          expiresAt: "2026-12-31T00:00:00Z",
          overview: SAMPLE_OVERVIEW,
          backendError: null,
        }),
        children: [
          {
            index: true,
            Component: ReposOverviewPage,
            HydrateFallback: () => null,
            loader: () => ({
              repos: [
                {
                  ...SAMPLE_REPOS[0]!,
                  forge: "github" as const,
                  token_env: null,
                  credential_profile_id: 99,
                  credential_profile_name: null,
                  credential_profile_auth_kind: "pat" as const,
                  auth_mode: "profile" as const,
                },
              ],
              total: 1,
              page: 1,
              pageSize: 50,
              filters: { q: "", forge: "", enabled: "" },
              settings: SAMPLE_SETTINGS,
              credentials: [],
              serverNowMs: Date.parse("2027-01-01T00:00:00Z"),
            }),
          },
          {
            path: "settings",
            Component: ServerSettingsPage,
            HydrateFallback: () => null,
            loader: () => ({
              settings: SAMPLE_SETTINGS,
              overview: SAMPLE_OVERVIEW,
              audit: [],
              auditTotal: 0,
              page: 1,
              pageSize: 50,
              filters: { actor: "", action: "", targetType: "" },
              credentials: [],
              credentialsTotal: 0,
              credentialsError: "backend credentials unavailable",
              discoverySources: [
                {
                  ...SAMPLE_DISCOVERY_SOURCE,
                  token_env: null,
                  credential_profile_id: 42,
                  credential_profile_name: "missing-named-profile",
                  credential_profile_auth_kind: "github_app" as const,
                  auth_mode: "profile" as const,
                },
              ],
              discoveryTotal: 1,
              serverNowMs: Date.parse("2027-01-01T00:00:00Z"),
            }),
          },
        ],
      },
    ]);

    const { unmount } = render(<SettingsErrStub initialEntries={["/settings?tab=credentials"]} />);
    expect(await screen.findByText(/Credentials \(!\)/)).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("backend credentials unavailable");
    expect(screen.getByText(/Unable to load credential profiles/i)).toBeInTheDocument();
    unmount();

    const { unmount: unmountDisc } = render(<SettingsErrStub initialEntries={["/settings?tab=discovery"]} />);
    const editSourceBtn = await screen.findByRole("button", {
      name: `Edit discovery source ${SAMPLE_DISCOVERY_SOURCE.org_or_group}`,
    });
    await user.click(editSourceBtn);
    const discSelect = await screen.findByLabelText(/Credential Profile \(github\)/i);
    expect(within(discSelect).getByRole("option", { name: /missing-named-profile/i })).toHaveValue("42");
    unmountDisc();

    render(<SettingsErrStub initialEntries={["/"]} />);
    const editRepoBtn = await screen.findByRole("button", {
      name: `Edit repository ${SAMPLE_REPOS[0]!.slug}`,
    });
    await user.click(editRepoBtn);
    const repoSelect = await screen.findByLabelText(/Credential Profile \(github\)/i);
    expect(within(repoSelect).getByRole("option", { name: /#99/ })).toHaveValue("99");
  });

  it("test_portal_branch_links_snapshots_route_and_history_sheet", async () => {
    // INV-WEB-CONSOLE-PORTAL-HISTORY-AND-BRANCH-LINKS
    const cookieHeader = createSessionCookie(
      { token: TEST_ADMIN_TOKEN, actor: "ops-history" },
      { CONSOLE_SESSION_SECRET: VALID_SECRET },
    ).split(";")[0]!;
    const pinnedTicket = "v1.eyJ2IjoxLCJyIjoxfQ.cGlubmVkX3NpZw";
    const relSha = "fedcba9876543210fedcba9876543210fedcba98";
    const mainOldSha = "1111111122222222333333334444444455555555";

    const origFetch = globalThis.fetch;
    const origSecret = process.env.CONSOLE_SESSION_SECRET;
    const origApiUrl = process.env.API_INDEX_URL;
    process.env.CONSOLE_SESSION_SECRET = VALID_SECRET;
    process.env.API_INDEX_URL = "http://api-index.test:8081";

    const upstreamCalls: Array<{ url: string; method: string; body: unknown }> = [];
    let mockUpstreamStatus = 200;
    let mockUpstreamError = "upstream failure";
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = String(init?.method ?? "GET");
        const body = init?.body ? JSON.parse(String(init.body)) : null;
        upstreamCalls.push({ url, method, body });
        if (mockUpstreamStatus !== 200) {
          return Response.json({ error: mockUpstreamError }, { status: mockUpstreamStatus });
        }
        if (url.endsWith("/v1/repos/1/portal/ticket")) {
          return Response.json({
            ticket: pinnedTicket,
            repo_id: 1,
            branch: body?.branch ?? "main",
            commit_sha: body?.sha ?? relSha,
            portal_prefix: `portals/repo-1/${body?.sha ?? relSha}`,
            portal_built_at: "2026-12-30T11:55:00Z",
            expires_at: "2027-01-01T18:00:00Z",
            portal_path: `/v1/portal/${pinnedTicket}/`,
          });
        }
        if (url.includes("/v1/repos/1/snapshots")) {
          return Response.json({
            repo_id: 1,
            default_branch: "main",
            limit: 25,
            items: [
              {
                id: 30,
                branch: "release/2.x",
                commit_sha: relSha,
                is_latest: true,
                schema_version: "4",
                embedding_schema_version: "harrier-v1",
                has_embeddings: true,
                built_at: "2026-12-30T11:55:00Z",
                has_portal: true,
                portal_built_at: "2026-12-30T11:55:00Z",
                portal_warning: null,
              },
            ],
          });
        }
        return Response.json({ error: "not found" }, { status: 404 });
      }),
    );

    const makeArgs = (url: string, params: Record<string, string | undefined>, init?: RequestInit) => ({
      request: new Request(url, init),
      params,
      context: {} as never,
      url: new URL(url),
      pattern: "",
    });

    try {
      // 1. /repos/:repoId/portal rejects non-GET/HEAD inside loader(), validates ?branch=&sha= (incl. control chars & br%C3%BCcke), forwards '+' and LATEST
      const openLoader405 = await repoPortalOpenLoader(
        makeArgs("http://console.test:3000/repos/1/portal", { repoId: "1" }, {
          method: "POST",
          headers: { Cookie: cookieHeader },
        }),
      );
      expect(openLoader405.status).toBe(405);
      expect(openLoader405.headers.get("Allow")).toBe("GET, HEAD");
      expect(openLoader405.headers.get("Cache-Control")).toBe("no-store");

      for (const badUrl of [
        "http://console.test:3000/repos/1/portal?branch=br%C3%BCcke",
        "http://console.test:3000/repos/1/portal?branch=main%0A",
        "http://console.test:3000/repos/1/portal?branch=%09",
        "http://console.test:3000/repos/1/portal?sha=not-hex",
        "http://console.test:3000/repos/1/portal?sha=latest%09",
      ]) {
        const badRes = await repoPortalOpenLoader(
          makeArgs(badUrl, { repoId: "1" }, { headers: { Cookie: cookieHeader } }),
        );
        expect(badRes.status).toBe(400);
        expect(badRes.headers.get("X-Content-Type-Options")).toBe("nosniff");
        expect(badRes.headers.get("Cache-Control")).toBe("no-store");
        expect(badRes.headers.get("Referrer-Policy")).toBe("no-referrer");
      }

      const openPlusBranch = await repoPortalOpenLoader(
        makeArgs(
          "http://console.test:3000/repos/1/portal?branch=release%2Fa%2Bb&sha=LATEST",
          { repoId: "1" },
          { headers: { Cookie: cookieHeader } },
        ),
      );
      expect(openPlusBranch.status).toBe(302);
      expect(upstreamCalls[0]).toEqual({
        url: "http://api-index.test:8081/v1/repos/1/portal/ticket",
        method: "POST",
        body: { branch: "release/a+b", sha: "latest" },
      });

      const openPinned = await repoPortalOpenLoader(
        makeArgs(
          `http://console.test:3000/repos/1/portal?branch=release%2F2.x&sha=${relSha}`,
          { repoId: "1" },
          { headers: { Cookie: cookieHeader } },
        ),
      );
      expect(openPinned.status).toBe(302);
      expect(openPinned.headers.get("Location")).toBe(`/portal/${pinnedTicket}/`);
      expect(upstreamCalls[1]).toEqual({
        url: "http://api-index.test:8081/v1/repos/1/portal/ticket",
        method: "POST",
        body: { branch: "release/2.x", sha: relSha },
      });

      // Unauthenticated redirect clears cookie and sends to /login (no ?next= pointing to raw JSON/launcher)
      await expect(
        repoPortalOpenLoader(makeArgs("http://console.test:3000/repos/1/portal", { repoId: "1" })),
      ).rejects.toSatisfy(
        (res: unknown) =>
          res instanceof Response && res.status === 302 && res.headers.get("Location") === "/login",
      );

      // 2. /repos/:repoId/snapshots enforces auth, returns 405 on action() and loader() POST, validates params, proxies no-store JSON
      await expect(
        repoSnapshotsLoader(makeArgs("http://console.test:3000/repos/1/snapshots", { repoId: "1" })),
      ).rejects.toSatisfy(
        (res: unknown) =>
          res instanceof Response && res.status === 302 && res.headers.get("Location") === "/login",
      );

      const snap405 = await repoSnapshotsAction();
      expect(snap405.status).toBe(405);
      expect(snap405.headers.get("Allow")).toBe("GET, HEAD");
      expect(snap405.headers.get("X-Content-Type-Options")).toBe("nosniff");

      const snapLoader405 = await repoSnapshotsLoader(
        makeArgs("http://console.test:3000/repos/1/snapshots", { repoId: "1" }, {
          method: "POST",
          headers: { Cookie: cookieHeader },
        }),
      );
      expect(snapLoader405.status).toBe(405);
      expect(snapLoader405.headers.get("Allow")).toBe("GET, HEAD");
      expect(snapLoader405.headers.get("Cache-Control")).toBe("no-store");

      for (const badSnapUrl of [
        "http://console.test:3000/repos/abc/snapshots",
        "http://console.test:3000/repos/1/snapshots?branch=..%2Fbad",
        "http://console.test:3000/repos/1/snapshots?branch=%0A",
        "http://console.test:3000/repos/1/snapshots?has_portal=maybe",
        "http://console.test:3000/repos/1/snapshots?has_portal=true%0A",
        "http://console.test:3000/repos/1/snapshots?limit=200",
        "http://console.test:3000/repos/1/snapshots?limit=%0A",
      ]) {
        const res = await repoSnapshotsLoader(
          makeArgs(badSnapUrl, { repoId: badSnapUrl.includes("/abc/") ? "abc" : "1" }, {
            headers: { Cookie: cookieHeader },
          }),
        );
        expect(res.status).toBe(400);
        expect(res.headers.get("Cache-Control")).toBe("no-store");
      }

      const snapOk = await repoSnapshotsLoader(
        makeArgs(
          "http://console.test:3000/repos/1/snapshots?branch=release%2Fa%2Bb&has_portal=true&limit=25",
          { repoId: "1" },
          { headers: { Cookie: cookieHeader } },
        ),
      );
      expect(snapOk.status).toBe(200);
      expect(snapOk.headers.get("Cache-Control")).toBe("no-store");
      expect(snapOk.headers.get("X-Content-Type-Options")).toBe("nosniff");
      expect(await snapOk.json()).toMatchObject({
        repo_id: 1,
        items: [{ branch: "release/2.x", commit_sha: relSha, has_portal: true }],
      });
      expect(upstreamCalls.at(-1)?.url).toBe(
        "http://api-index.test:8081/v1/repos/1/snapshots?branch=release%2Fa%2Bb&has_portal=true&limit=25",
      );

      // Upstream 401/403 redirect to /login (no raw JSON ?next=) and clear cookie; 404/503 surface cleanly with no-store
      for (const authStatus of [401, 403]) {
        mockUpstreamStatus = authStatus;
        mockUpstreamError = "token revoked";
        for (const [loaderFn, targetUrl] of [
          [repoPortalOpenLoader, "http://console.test:3000/repos/1/portal?branch=main"],
          [repoSnapshotsLoader, "http://console.test:3000/repos/1/snapshots?limit=10"],
        ] as const) {
          await expect(
            loaderFn(makeArgs(targetUrl, { repoId: "1" }, { headers: { Cookie: cookieHeader } })),
          ).rejects.toSatisfy(
            (res: unknown) =>
              res instanceof Response &&
              res.status === 302 &&
              res.headers.get("Location") === "/login" &&
              (res.headers.get("Set-Cookie") ?? "").includes("Expires=Thu, 01 Jan 1970 00:00:00 GMT"),
          );
        }
      }
      for (const errStatus of [404, 503]) {
        mockUpstreamStatus = errStatus;
        mockUpstreamError = `upstream-${errStatus}`;
        const portalErr = await repoPortalOpenLoader(
          makeArgs("http://console.test:3000/repos/1/portal", { repoId: "1" }, {
            headers: { Cookie: cookieHeader },
          }),
        );
        expect(portalErr.status).toBe(errStatus);
        expect(portalErr.headers.get("Cache-Control")).toBe("no-store");
        expect(await portalErr.text()).toBe(`upstream-${errStatus}`);

        const snapErr = await repoSnapshotsLoader(
          makeArgs("http://console.test:3000/repos/1/snapshots", { repoId: "1" }, {
            headers: { Cookie: cookieHeader },
          }),
        );
        expect(snapErr.status).toBe(errStatus);
        expect(snapErr.headers.get("Cache-Control")).toBe("no-store");
        expect(await snapErr.json()).toEqual({ error: `upstream-${errStatus}` });
      }
      mockUpstreamStatus = 200;

      // 3. UI: main without portal + release/2.x with portal, '+' branch encoding, untracked historical branch,
      //    has_portal=true + non-fatal warning, loading/aria-busy/dimmed rows/error/Retry/empty/50-item truncation,
      //    disabled & portal-off banners, and Repo A -> Repo B switching
      const repoMainNoPortal: AdminRepoItem = {
        ...SAMPLE_REPOS[0]!,
        tracked_branches: ["main", "release/*"],
        latest_snapshot: {
          ...SAMPLE_REPOS[0]!.latest_snapshot!,
          has_portal: false,
          portal_prefix: null,
          portal_built_at: null,
          portal_warning: null,
        },
        branch_snapshots: [
          {
            ...SAMPLE_REPOS[0]!.latest_snapshot!,
            has_portal: false,
            portal_prefix: null,
            portal_built_at: null,
            portal_warning: null,
          },
          {
            ...SAMPLE_REPOS[0]!.latest_snapshot!,
            id: 22,
            branch: "release/a+b",
            commit_sha: relSha,
            has_portal: true,
            portal_prefix: `portals/repo-1/${relSha}`,
          },
        ],
      };
      const repoDisabled: AdminRepoItem = {
        ...SAMPLE_REPOS[1]!,
        id: 2,
        slug: "acme/disabled-repo",
        default_branch: "main",
        enabled: false,
        portal_enabled: true,
        latest_snapshot: null,
        branch_snapshots: [],
      };
      const repoPortalOff: AdminRepoItem = {
        ...SAMPLE_REPOS[1]!,
        id: 3,
        slug: "acme/portal-off-repo",
        default_branch: "main",
        enabled: true,
        portal_enabled: false,
        latest_snapshot: null,
        branch_snapshots: [],
      };

      const historyCalls: string[] = [];
      const historyItemsRepo1 = [
        {
          id: 22,
          branch: "release/a+b",
          commit_sha: relSha,
          is_latest: true,
          schema_version: "4",
          embedding_schema_version: "harrier-v1",
          has_embeddings: true,
          built_at: "2026-12-30T11:55:00Z",
          has_portal: true,
          portal_built_at: "2026-12-30T11:55:00Z",
          portal_warning: "non-fatal live warning",
        },
        {
          id: 21,
          branch: "legacy/1.x",
          commit_sha: mainOldSha,
          is_latest: false,
          schema_version: "4",
          embedding_schema_version: "",
          has_embeddings: false,
          built_at: "2026-12-30T10:00:00Z",
          has_portal: false,
          portal_built_at: null,
          portal_warning: "portal build failed (exit 2)",
        },
      ];
      let failNextHistoryLoad = false;
      let returnEmptyForRepo1 = false;
      let returnFiftyForRepo2 = false;
      let releaseDelayedHistory: () => void = () => {};
      let delayNextHistory = false;

      const HistoryStub = createRoutesStub([
        {
          path: "/",
          Component: ConsoleLayout,
          HydrateFallback: () => null,
          loader: () => ({ actor: "ops-history", overview: SAMPLE_OVERVIEW }),
          children: [
            {
              index: true,
              Component: ReposOverviewPage,
              loader: () => ({
                repos: [repoMainNoPortal, repoDisabled, repoPortalOff],
                total: 3,
                page: 1,
                pageSize: 50,
                filters: { q: "", forge: "", enabled: "" },
                settings: SAMPLE_SETTINGS,
                serverNowMs: Date.parse("2026-12-30T12:00:00Z"),
              }),
            },
          ],
        },
        {
          path: "/repos/:repoId/snapshots",
          loader: async ({ request, params }) => {
            historyCalls.push(request.url);
            if (delayNextHistory) {
              delayNextHistory = false;
              await new Promise<void>((resolve) => {
                releaseDelayedHistory = resolve;
              });
            }
            if (failNextHistoryLoad) {
              failNextHistoryLoad = false;
              return Response.json({ error: "snapshots backend down" }, { status: 503 });
            }
            const u = new URL(request.url);
            const branch = u.searchParams.get("branch");
            const hasPortal = u.searchParams.get("has_portal");
            if (params.repoId === "2") {
              const items = returnFiftyForRepo2
                ? Array.from({ length: 50 }, (_, idx) => ({
                    id: 200 + idx,
                    branch: "main",
                    commit_sha: `${String(idx).padStart(8, "0")}${"a".repeat(32)}`,
                    is_latest: idx === 0,
                    schema_version: "4",
                    embedding_schema_version: "",
                    has_embeddings: false,
                    built_at: "2026-12-30T10:00:00Z",
                    has_portal: true,
                    portal_built_at: "2026-12-30T10:00:00Z",
                    portal_warning: null,
                  }))
                : [
                    {
                      id: 99,
                      branch: "main",
                      commit_sha: mainOldSha,
                      is_latest: true,
                      schema_version: "4",
                      embedding_schema_version: "",
                      has_embeddings: false,
                      built_at: "2026-12-30T10:00:00Z",
                      has_portal: true,
                      portal_built_at: "2026-12-30T10:00:00Z",
                      portal_warning: null,
                    },
                  ];
              return Response.json({ repo_id: 2, default_branch: "main", items, limit: 50 });
            }
            if (params.repoId === "3") {
              return Response.json({
                repo_id: 3,
                default_branch: "main",
                limit: 50,
                items: [
                  {
                    id: 199,
                    branch: "main",
                    commit_sha: mainOldSha,
                    is_latest: true,
                    schema_version: "4",
                    embedding_schema_version: "",
                    has_embeddings: false,
                    built_at: "2026-12-30T10:00:00Z",
                    has_portal: true,
                    portal_built_at: "2026-12-30T10:00:00Z",
                    portal_warning: null,
                  },
                ],
              });
            }
            if (returnEmptyForRepo1) {
              return Response.json({ repo_id: 1, default_branch: "main", items: [], limit: 50 });
            }
            const filtered = historyItemsRepo1.filter((item) => {
              if (branch && item.branch !== branch) return false;
              if (hasPortal === "true" && !item.has_portal) return false;
              return true;
            });
            return Response.json({
              repo_id: 1,
              default_branch: "main",
              items: filtered,
              limit: 50,
            });
          },
        },
      ]);

      const user = userEvent.setup();
      render(<HistoryStub initialEntries={["/"]} />);

      // Zero extra snapshot history calls on initial `/` render
      expect(historyCalls).toHaveLength(0);

      // Repo #1 has main WITHOUT portal and release/a+b WITH portal -> default Open Portal hidden, repo badge "portal live", '+' encoded as %2B
      const branchPortalLink = await screen.findByRole("link", {
        name: "Open portal for acme/payments branch release/a+b",
      });
      expect(document.getElementById("open-portal-1-link")).toBeNull();
      expect(screen.getByText("portal live")).toBeInTheDocument();
      expect(branchPortalLink).toHaveAttribute(
        "href",
        `/repos/1/portal?branch=release%2Fa%2Bb&sha=${relSha}`,
      );
      expect(branchPortalLink).toHaveAttribute("target", "_blank");
      expect(branchPortalLink).toHaveAttribute("rel", "noopener noreferrer");

      // Open Portal History sheet on demand for Repo #1
      await user.click(screen.getByRole("button", { name: "Portal history for acme/payments" }));
      const dialog = await screen.findByRole("dialog");

      // Item with BOTH has_portal: true AND non-fatal portal_warning displays portal: live AND warning text
      expect(await within(dialog).findByText("portal: live")).toBeInTheDocument();
      expect(within(dialog).getByText("non-fatal live warning")).toBeInTheDocument();
      expect(within(dialog).getByText("portal: warning")).toBeInTheDocument();
      expect(within(dialog).getByText("portal build failed (exit 2)")).toBeInTheDocument();

      // Untracked historical branch 'legacy/1.x' returned by API appears in dropdown options
      const branchSelect = within(dialog).getByLabelText("Filter snapshots by branch");
      expect(
        await within(branchSelect).findByRole("option", { name: "legacy/1.x" }),
      ).toBeInTheDocument();

      const pinnedLink = within(dialog).getByRole("link", {
        name: "Open Portal for release/a+b @ fedcba98",
      });
      expect(pinnedLink).toHaveAttribute(
        "href",
        `/repos/1/portal?branch=release%2Fa%2Bb&sha=${relSha}`,
      );

      // Delayed filter reload shows aria-busy="true", Loading indicator, and dimmed stale rows
      delayNextHistory = true;
      await user.click(within(dialog).getByLabelText("Portals only"));
      await waitFor(() => {
        expect(dialog.querySelector("[aria-busy='true']")).not.toBeNull();
        expect(within(dialog).getByText("Loading snapshots…")).toBeInTheDocument();
        expect(dialog.querySelector(".opacity-60")).not.toBeNull();
      });
      releaseDelayedHistory();
      await waitFor(() => {
        expect(historyCalls.some((u) => u.includes("has_portal=true"))).toBe(true);
        expect(within(dialog).queryByText("portal build failed (exit 2)")).not.toBeInTheDocument();
      });

      // Trigger error state on branch filter -> shows error alert with Retry button; retrying clears error and loads empty state
      failNextHistoryLoad = true;
      await user.selectOptions(branchSelect, "release/a+b");
      expect(await within(dialog).findByText("snapshots backend down")).toBeInTheDocument();
      const retryBtn = within(dialog).getByRole("button", { name: "Retry" });
      returnEmptyForRepo1 = true;
      delayNextHistory = true;
      await user.click(retryBtn);
      await waitFor(() => {
        expect(within(dialog).queryByText("snapshots backend down")).not.toBeInTheDocument();
        expect(within(dialog).getByText("Loading snapshots…")).toBeInTheDocument();
      });
      releaseDelayedHistory();
      expect(
        await within(dialog).findByText("No retained snapshots match the selected filters."),
      ).toBeInTheDocument();

      // Switch Repo A -> Repo B (disabled repo with 50 items -> warning banner, repo paused, and truncation note)
      await user.click(within(dialog).getByRole("button", { name: "Close portal history drawer" }));
      returnFiftyForRepo2 = true;
      await user.click(screen.getByRole("button", { name: "Portal history for acme/disabled-repo" }));
      const dialog2 = await screen.findByRole("dialog");
      expect(await within(dialog2).findByText(/acme\/disabled-repo/)).toBeInTheDocument();
      expect(
        within(dialog2).getByText(/Repository is disabled\. Re-enable it before launching portal bundles\./),
      ).toBeInTheDocument();
      expect(
        await within(dialog2).findByText("Showing newest 50 snapshots — filter by branch to narrow"),
      ).toBeInTheDocument();
      expect(within(dialog2).getAllByText("repo paused").length).toBeGreaterThan(0);

      // Switch Repo B -> Repo C (portal_enabled=false -> portal-off warning banner and 'portal off' label)
      await user.click(within(dialog2).getByRole("button", { name: "Close portal history drawer" }));
      await user.click(screen.getByRole("button", { name: "Portal history for acme/portal-off-repo" }));
      const dialog3 = await screen.findByRole("dialog");
      expect(await within(dialog3).findByText(/acme\/portal-off-repo/)).toBeInTheDocument();
      expect(
        within(dialog3).getByText(/Portal hosting is disabled for this repository\./),
      ).toBeInTheDocument();
      expect(await within(dialog3).findByText("portal off")).toBeInTheDocument();
    } finally {
      globalThis.fetch = origFetch;
      if (origSecret === undefined) delete process.env.CONSOLE_SESSION_SECRET;
      else process.env.CONSOLE_SESSION_SECRET = origSecret;
      if (origApiUrl === undefined) delete process.env.API_INDEX_URL;
      else process.env.API_INDEX_URL = origApiUrl;
    }
  });

  it("rejects cross-origin and missing-Origin POST actions with 403 across all mutating routes (H15)", async () => {
    await withAdminCookie(async (cookie) => {
      const routes: Array<{
        name: string;
        fn: (args: never) => Promise<unknown>;
        url: string;
        fields: Record<string, string>;
      }> = [
        { name: "repos", fn: reposAction, url: "http://console.local/", fields: { intent: "delete_repo", repo_id: "1" } },
        { name: "jobs", fn: jobsAction, url: "http://console.local/jobs", fields: { intent: "cancel_job", job_id: "42" } },
        { name: "tokens", fn: tokensAction, url: "http://console.local/tokens", fields: { intent: "revoke_token", token_id: "7" } },
        {
          name: "settings-credential",
          fn: settingsAction,
          url: "http://console.local/settings",
          fields: { intent: "delete_credential", credential_id: "7" },
        },
      ];

      const badHeadersList: Array<Record<string, string>> = [
        { Cookie: cookie },
        { Cookie: cookie, Origin: "http://evil.console.local" },
        { Cookie: cookie, "Sec-Fetch-Site": "same-site", Origin: "http://docs.console.local" },
      ];
      for (const r of routes) {
        for (const badHeaders of badHeadersList) {
          const fd = new FormData();
          for (const [k, v] of Object.entries(r.fields)) fd.set(k, v);
          await expect(
            r.fn({
              request: new Request(r.url, { method: "POST", headers: badHeaders, body: fd }),
              params: {},
              context: {},
            } as never),
            `${r.name} should reject CSRF headers`,
          ).rejects.toSatisfy((res: unknown) => res instanceof Response && res.status === 403);
        }
      }
    });
  });

  it("preserves HTTP 400 BulkImport per-item errors[] in server action & renders them cleanly in BulkImportSheet (M26, L-WEB-6)", async () => {
    const user = userEvent.setup();

    await withAdminCookie(async (cookie) => {
      vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
        Response.json(
          {
            error: "Bulk import validation failed for 2 item(s).",
            errors: [
              { index: 0, slug: "acme/one", error: "clone_url blocked by SSRF policy" },
              { index: 1, slug: "acme/two", error: "token_env not in ALLOWED_SECRET_ENVS" },
            ],
          },
          { status: 400 },
        ),
      );
      const fd = new FormData();
      fd.set("intent", "bulk_import");
      fd.set(
        "manifest",
        JSON.stringify([
          { slug: "acme/one", forge: "github", clone_url: "https://github.com/acme/one.git" },
          { slug: "acme/two", forge: "github", token_env: "CUSTOM_TOK" },
        ]),
      );
      const res = (await reposAction({
        request: new Request("http://console.local/", {
          method: "POST",
          headers: { Cookie: cookie, Origin: "http://console.local" },
          body: fd,
        }),
        params: {},
        context: {},
      } as never)) as Response;
      expect(res.status).toBe(400);
      expect(await res.json()).toEqual({
        error: "Bulk import validation failed for 2 item(s).",
        errors: [
          { index: 0, slug: "acme/one", error: "clone_url blocked by SSRF policy" },
          { index: 1, slug: "acme/two", error: "token_env not in ALLOWED_SECRET_ENVS" },
        ],
      });
    });

    const BulkErrStub = createRoutesStub([
      {
        path: "/",
        Component: ConsoleLayout,
        HydrateFallback: () => null,
        loader: () => ({ actor: "ops@acme", overview: SAMPLE_OVERVIEW, backendError: null }),
        children: [
          {
            index: true,
            Component: ReposOverviewPage,
            HydrateFallback: () => null,
            loader: () => ({
              repos: SAMPLE_REPOS,
              total: 2,
              page: 1,
              pageSize: 50,
              filters: { q: "", forge: "", enabled: "" },
              settings: SAMPLE_SETTINGS,
              serverNowMs: Date.parse("2026-12-30T12:00:00Z"),
            }),
            action: async () =>
              Response.json(
                {
                  error: "Bulk import validation failed for 2 item(s).",
                  errors: [
                    { index: 0, slug: "acme/payments", error: "clone_url blocked by SSRF policy" },
                    { index: 1, slug: "acme/billing", error: "token_env not allowlisted" },
                  ],
                },
                { status: 400 },
              ),
          },
        ],
      },
    ]);

    render(<BulkErrStub initialEntries={["/"]} />);
    await user.click(await screen.findByRole("button", { name: /Bulk Import/i }));
    const dialog = await screen.findByRole("dialog");

    // L-WEB-6: oversized file rejected & input reset cleanly
    const fileInput = dialog.querySelector("#bulk-import-file-input") as HTMLInputElement;
    const hugeFile = new File([new Uint8Array(2 * 1024 * 1024 + 10)], "huge.json", {
      type: "application/json",
    });
    await user.upload(fileInput, hugeFile);
    expect(await within(dialog).findByText(/exceeds the 2\.0 MiB bulk import limit/i)).toBeInTheDocument();
    expect(fileInput.value).toBe("");

    await user.click(within(dialog).getByRole("button", { name: "Load YAML Example" }));
    await user.click(within(dialog).getByRole("button", { name: /Import 2 Repos/i }));

    expect(await within(dialog).findByText(/Bulk import validation failed for 2 item\(s\)\./i)).toBeInTheDocument();
    expect(within(dialog).getByText(/Item #1 \(acme\/payments\):/)).toBeInTheDocument();
    expect(within(dialog).getByText(/clone_url blocked by SSRF policy/)).toBeInTheDocument();
    expect(within(dialog).getByText(/Item #2 \(acme\/billing\):/)).toBeInTheDocument();
    expect(within(dialog).getByText(/token_env not allowlisted/)).toBeInTheDocument();
  });

  it("keeps ConsoleLayout shell (sidebar, offline banner, Refresh, Logout) mounted on child loader 503 with <h1> heading (M28, L-WEB-5, L-WEB-8)", async () => {
    const DegradedStub = createRoutesStub([
      {
        path: "/",
        Component: ConsoleLayout,
        HydrateFallback: () => null,
        loader: () => ({
          actor: "ops@acme",
          expiresAt: "2026-12-31T00:00:00Z",
          overview: null,
          backendError: "API Index server unreachable: ECONNREFUSED",
        }),
        children: [
          {
            index: true,
            Component: ReposOverviewPage,
            ErrorBoundary: ReposErrorBoundary,
            HydrateFallback: () => null,
            loader: () => {
              throw new Response("API Index server unreachable: ECONNREFUSED", { status: 503 });
            },
          },
          {
            path: "jobs",
            Component: JobsQueuePage,
            ErrorBoundary: JobsErrorBoundary,
            HydrateFallback: () => null,
            loader: () => {
              throw new Response("Jobs upstream 503", { status: 503 });
            },
          },
          {
            path: "tokens",
            Component: ApiTokensPage,
            ErrorBoundary: TokensErrorBoundary,
            HydrateFallback: () => null,
            loader: () => {
              throw new Response("Tokens upstream 503", { status: 503 });
            },
          },
          {
            path: "settings",
            Component: ServerSettingsPage,
            ErrorBoundary: SettingsErrorBoundary,
            HydrateFallback: () => null,
            loader: () => {
              throw new Response("Settings upstream 503", { status: 503 });
            },
          },
        ],
      },
    ]);

    render(<DegradedStub initialEntries={["/"]} />);
    // Child ErrorBoundary renders inside Outlet with proper <h1> heading (L-WEB-8)
    const errHeading = await screen.findByRole("heading", { level: 1, name: /HTTP 503/i });
    expect(errHeading).toBeInTheDocument();
    // ConsoleLayout shell stays mounted: sidebar nav, offline status pill, offline banner, Refresh, Logout
    expect(screen.getByRole("navigation", { name: "Primary console navigation" })).toBeInTheDocument();
    expect(document.getElementById("api-index-status")).toHaveTextContent("API Offline");
    expect(document.getElementById("layout-backend-error")).toHaveTextContent("ECONNREFUSED");
    expect(document.getElementById("refresh-telemetry-btn")).toBeInTheDocument();
    expect(document.querySelectorAll("#logout-btn")).toHaveLength(1);
    // WCAG 2.5.3 Label in Name + aria-pressed on density/theme toggles
    expect(document.getElementById("density-toggle-btn")).toHaveAttribute("aria-pressed", "false");
    expect(document.getElementById("density-toggle-btn")).toHaveAttribute("aria-label", "Compact density");
    expect(document.getElementById("theme-toggle-btn")).toHaveAttribute("aria-pressed", "false");
    expect(document.getElementById("theme-toggle-btn")).toHaveAttribute("aria-label", "Dark mode");
    // L-WEB-3: root.tsx has no external Google Fonts links
    expect("links" in rootModule).toBe(false);
  });

  it("handles out-of-range pagination (M30), invalid /jobs repo_id feedback & immutable edit forge (M32), paginated /tokens + repo selector (M27), and WCAG 2.2 tabs/a11y/SheetBody (M33, L-WEB-1, L-WEB-7)", async () => {
    const user = userEvent.setup();

    // 1. /jobs?repo_id=abc surfaces validation error without silently calling api-index
    await withAdminCookie(async (cookie) => {
      const fetchSpy = vi.spyOn(globalThis, "fetch");
      const badJobs = await jobsLoader({
        request: new Request("http://console.local/jobs?repo_id=abc", {
          headers: { Cookie: cookie },
        }),
        params: {},
        context: {},
      } as never);
      expect(badJobs.jobs).toEqual([]);
      expect(badJobs.repoIdError).toContain("positive integer");
      expect(fetchSpy).not.toHaveBeenCalled();

      // M27: /tokens?status=active&page=2 forwards include_revoked=false, limit=50, offset=50
      const tokenUrls: string[] = [];
      fetchSpy.mockImplementation(async (input) => {
        tokenUrls.push(String(input));
        return Response.json({ items: [], total: 120, limit: 50, offset: 50 });
      });
      const tokLoaded = await tokensLoader({
        request: new Request("http://console.local/tokens?status=active&page=2&repo_q=pay&repo_page=2", {
          headers: { Cookie: cookie },
        }),
        params: {},
        context: {},
      } as never);
      expect(tokLoaded.total).toBe(120);
      expect(tokLoaded.statusFilter).toBe("active");
      expect(tokenUrls.some((u) => u.includes("/v1/admin/tokens?include_revoked=false&limit=50&offset=50"))).toBe(true);
      expect(tokenUrls.some((u) => u.includes("/v1/admin/repos?q=pay&limit=50&offset=50"))).toBe(true);
    });

    // 2. UI verification across /, /jobs, /tokens, /settings
    const duplicateSlugRepos: AdminRepoItem[] = [
      { ...SAMPLE_REPOS[0]!, id: 1, forge: "github", slug: "acme/shared" },
      { ...SAMPLE_REPOS[0]!, id: 2, forge: "gitlab", slug: "acme/shared" },
    ];
    const dupSlugToken: ApiTokenRecord = {
      ...SAMPLE_TOKENS[0]!,
      id: 99,
      repo_ids: [1, 2],
    };

    const UxStub = createRoutesStub([
      {
        path: "/",
        Component: ConsoleLayout,
        HydrateFallback: () => null,
        loader: () => ({ actor: "ops@acme", overview: SAMPLE_OVERVIEW, backendError: null }),
        children: [
          {
            index: true,
            Component: ReposOverviewPage,
            HydrateFallback: () => null,
            loader: ({ request }) => {
              const p = Number(new URL(request.url).searchParams.get("page") || "1");
              return {
                repos: p > 1 ? [] : SAMPLE_REPOS,
                total: 2,
                page: p,
                pageSize: 50,
                filters: { q: "", forge: "", enabled: "" },
                settings: SAMPLE_SETTINGS,
                serverNowMs: Date.parse("2026-12-30T12:00:00Z"),
              };
            },
          },
          {
            path: "jobs",
            Component: JobsQueuePage,
            HydrateFallback: () => null,
            loader: () => ({
              jobs: [],
              total: 2,
              page: 3,
              pageSize: 50,
              filters: { status: "failed", repoId: "abc" },
              repoIdError: "Repository ID must be a positive integer.",
              serverNowMs: Date.parse("2026-12-30T12:00:00Z"),
            }),
          },
          {
            path: "tokens",
            Component: ApiTokensPage,
            HydrateFallback: () => null,
            loader: () => ({
              tokens: [dupSlugToken],
              total: 120,
              page: 1,
              pageSize: 50,
              statusFilter: "all" as const,
              repos: duplicateSlugRepos,
              reposTotal: 600,
              repoPage: 1,
              repoPageSize: 50,
              repoQuery: "",
              serverNowMs: Date.parse("2026-12-30T12:00:00Z"),
            }),
          },
          {
            path: "settings",
            Component: ServerSettingsPage,
            HydrateFallback: () => null,
            loader: () => ({
              settings: SAMPLE_SETTINGS,
              audit: [],
              auditTotal: 1,
              discoverySources: [SAMPLE_DISCOVERY_SOURCE],
              discoveryTotal: 1,
              credentials: [],
              credentialsTotal: 0,
              credentialsError: null,
              page: 4,
              pageSize: 50,
              filters: { actor: "", action: "", targetType: "" },
              serverNowMs: Date.parse("2026-12-30T12:00:00Z"),
            }),
          },
        ],
      },
    ]);

    // M30 on `/` page=5 -> out-of-range message + Back to page 1 button, then edit forge is disabled (M32)
    render(<UxStub initialEntries={["/?page=5"]} />);
    expect(await screen.findByText(/Page 5 is out of range/i)).toBeInTheDocument();
    const backBtn = screen.getAllByRole("button", { name: "Back to page 1" })[0]!;
    await user.click(backBtn);
    expect(await screen.findByText("acme/payments")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Edit repository acme/payments" }));
    const editRepoDialog = await screen.findByRole("dialog");
    expect(within(editRepoDialog).getByLabelText("Git Forge")).toBeDisabled();
    expect(within(editRepoDialog).getByText("Forge cannot be changed after creation.")).toBeInTheDocument();
    await user.click(within(editRepoDialog).getByRole("button", { name: "Cancel" }));

    // M32 + M33 on `/jobs` -> invalid repo_id alert + aria-invalid + status pill aria-pressed
    await user.click(screen.getByRole("link", { name: /Index Jobs/i }));
    expect(await screen.findByText("Repository ID must be a positive integer.")).toBeInTheDocument();
    expect(document.getElementById("jobs-repo-filter")).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByRole("button", { name: "failed" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "All" })).toHaveAttribute("aria-pressed", "false");

    // M27 + M33 + L-WEB-7 on `/tokens` -> total (120), pagination, labeled repo search, server pagination for 600 repos
    await user.click(screen.getByRole("link", { name: /API Tokens/i }));
    expect(await screen.findByText("Managed API Tokens (120)")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "All Tokens" })).toHaveAttribute("aria-pressed", "true");
    await user.click(screen.getByRole("button", { name: /Create API Token/i }));
    const tokDialog = await screen.findByRole("dialog");
    await user.selectOptions(within(tokDialog).getByLabelText("Repository Scope"), "selected_repos");
    expect(within(tokDialog).getByLabelText("Filter repositories by slug")).toBeInTheDocument();
    expect(within(tokDialog).getByText(/Page 1 of 12 \(600 repos\)/i)).toBeInTheDocument();
    await user.click(within(tokDialog).getByRole("button", { name: "Cancel" }));

    // M30 + M33 + L-WEB-1 on `/settings` -> out-of-range audit page, ARIA tabpanel + ArrowRight nav across all 3 tabs, SheetBody padding
    await user.click(screen.getByRole("link", { name: /Settings & Audit/i }));
    expect(await screen.findByText(/Page 4 is out of range/i)).toBeInTheDocument();
    const generalTab = document.getElementById("settings-tab-general")!;
    expect(generalTab).toHaveAttribute("aria-controls", "settings-panel-general");
    expect(screen.getByRole("tabpanel")).toHaveAttribute("aria-labelledby", "settings-tab-general");

    generalTab.focus();
    await user.keyboard("{ArrowRight}");
    const credTab = document.getElementById("settings-tab-credentials")!;
    expect(credTab).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("tabpanel")).toHaveAttribute("aria-labelledby", "settings-tab-credentials");

    // L-WEB-1: Credential drawer has SheetBody
    await user.click(document.getElementById("add-credential-btn")!);
    const credDialog = await screen.findByRole("dialog");
    expect(credDialog.querySelector('[data-slot="sheet-body"]')).not.toBeNull();
    await user.click(within(credDialog).getByRole("button", { name: "Cancel" }));

    // ArrowRight again -> Discovery Sources tab + SheetBody on Discovery drawer
    credTab.focus();
    await user.keyboard("{ArrowRight}");
    const discTab = document.getElementById("settings-tab-discovery")!;
    expect(discTab).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("tabpanel")).toHaveAttribute("aria-labelledby", "settings-tab-discovery");

    await user.click(document.getElementById("add-discovery-source-btn")!);
    const discDialog = await screen.findByRole("dialog");
    expect(discDialog.querySelector('[data-slot="sheet-body"]')).not.toBeNull();
  }, 15_000);
});
