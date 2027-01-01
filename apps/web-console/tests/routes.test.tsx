import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createRoutesStub } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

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
import LoginPage from "../app/routes/login";
import JobsQueuePage, {
  action as jobsAction,
  loader as jobsLoader,
  meta as jobsMeta,
} from "../app/routes/jobs";
import ReposOverviewPage, {
  action as reposAction,
  loader as reposLoader,
  meta as reposMeta,
} from "../app/routes/repos";
import ServerSettingsPage, {
  action as settingsAction,
  discoveryStatusTone,
  loader as settingsLoader,
  meta as settingsMeta,
} from "../app/routes/settings";
import ApiTokensPage, {
  action as tokensAction,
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
          request: new Request(url, { method: "POST", headers: { Cookie: cookie }, body: fd }),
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
          clone_url: "https://github.com/acme/search.git",
          token_env: "GITHUB_TOKEN",
          enabled: "on",
          index_enabled: "on",
          trigger_rebuild: "on",
        }),
      ).toMatchObject({ ok: true, message: expect.stringContaining("acme/search") });

      // Reject non-HTTPS clone_url and reserved control-plane env var refs with HTTP 400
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

      // Rebuild Now posts to POST /v1/admin/repos/1/rebuild
      expect(
        await postForm(reposAction, "http://console.local/", {
          intent: "rebuild_repo",
          repo_id: "1",
        }),
      ).toMatchObject({ ok: true, message: expect.stringContaining("job #99") });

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

      const createdTok = await postForm(tokensAction, "http://console.local/tokens", {
        intent: "create_token",
        name: "ci-reader",
        role: "read",
        scope_mode: "selected_repos",
        repo_ids: ["1"],
        rate_limit_rpm: "90",
        expires_in_days: "30",
      });
      expect(createdTok).toMatchObject({
        ok: true,
        createdToken: { plaintext_token: "eidos_rk_reveal_once_sample_value" },
      });

      expect(
        await postForm(tokensAction, "http://console.local/tokens", {
          intent: "revoke_token",
          token_id: "7",
        }),
      ).toMatchObject({ ok: true, message: expect.stringContaining("#7") });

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
});
