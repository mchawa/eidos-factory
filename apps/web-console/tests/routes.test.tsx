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
              page: 1,
              pageSize: 50,
              filters: { actor: "", action: "", targetType: "" },
              serverNowMs: Date.parse("2026-12-30T12:00:00Z"),
            }),
            action: async ({ request }) => {
              const fields = await readForm(request);
              submitted.push({ route: "/settings", fields });
              return { ok: true, message: "Settings saved." };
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
  });

  it("renders GitHub App badge in repo table, shows read-only notice in RepoEditorSheet, and omits unchanged token_env on edit", async () => {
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
              repos: [githubAppRepo],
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
    expect(screen.queryByText("token: —")).not.toBeInTheDocument();

    // Open edit drawer and verify read-only GitHub App info notice + omitted token_env on save
    await user.click(screen.getByRole("button", { name: "Edit repository acme/app-auth-repo" }));
    const editDialog = await screen.findByRole("dialog");
    expect(within(editDialog).getByText(/Authenticated via/i)).toBeInTheDocument();
    expect(within(editDialog).getByText("GitHub App #101 (inst #202)")).toBeInTheDocument();
    expect(within(editDialog).getByText(/token_env/i)).toBeInTheDocument();

    await user.click(within(editDialog).getByRole("button", { name: "Save Repository" }));
    await waitFor(() => {
      expect(submitted).toHaveLength(1);
    });
    expect(submitted[0]?.intent).toBe("save_repo");
    expect(submitted[0]?.repo_id).toBe("9");
    expect("token_env" in (submitted[0] ?? {})).toBe(false);

    // Server action also omits token_env from upstream PATCH JSON when absent from FormData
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
          headers: { Cookie: cookie },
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
      badRebuildFd.set("branch", "café");
      const badRebuildRes = (await reposAction({
        request: new Request("http://console.local/", {
          method: "POST",
          headers: { Cookie: cookie },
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
});

