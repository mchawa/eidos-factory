import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createRoutesStub } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import { createOperatorSessionCookie } from "../app/lib/session.server";
import type { RemoteIndexPayload } from "../app/lib/types";
import ConsoleLayout, {
  loader as layoutLoader,
  SSE_MUTATION_EVENTS,
} from "../app/routes/console-layout";
import { loader as missionControlLoader } from "../app/routes/mission-control";
import RemoteIndexPage, {
  action as remoteIndexAction,
  buildDeveloperPullSnippet,
  buildEidosYamlSnippet,
  loader as remoteIndexLoader,
} from "../app/routes/remote-index";
import SetupWizardPage, {
  action as setupAction,
  loader as setupLoader,
} from "../app/routes/setup";

const SAMPLE_REMOTE_INDEX: RemoteIndexPayload = {
  deployment_mode: "index_only",
  index_service_configured: true,
  index_service_reachable: true,
  index_service_error: null,
  settings: {
    enable_embeddings: true,
    history_depth: 500,
    max_snapshots: 5,
    poll_interval_seconds: 0,
    public_url: "https://index.acme.internal",
  },
  embeddings: {
    enabled: true,
    ready: true,
    model_id: "harrier-oss-v1-270m",
    embedding_dim: 768,
    model_dir: "/var/lib/eidos/models",
    last_error: null,
  },
  model_dir: "/var/lib/eidos/models",
  repos: [
    {
      id: 1,
      slug: "acme/payments",
      forge: "github",
      default_branch: "main",
      clone_url: "https://github.com/acme/payments.git",
      token_env: "GITHUB_TOKEN",
      webhook_secret_env: "GITHUB_WEBHOOK_SECRET",
      api_base_url: null,
      enabled: true,
      indexed_main_sha: "abcdef1234567890abcdef1234567890abcdef12",
      index_enabled: true,
      index_history_depth: 250,
      index_max_snapshots: 3,
      created_at: "2026-12-26T00:00:00Z",
      snapshot: {
        latest_sha: "abcdef1234567890abcdef1234567890abcdef12",
        latest_built_at: "2026-12-26T20:00:00Z",
        snapshot_count: 2,
        schema_version: "2.28.0",
        embedding_schema_version: "1",
        has_embeddings: true,
        embedding_warning: null,
        rebuilding: false,
        last_error: null,
      },
    },
    {
      id: 2,
      slug: "acme/billing",
      forge: "gitlab",
      default_branch: "trunk",
      clone_url: "https://gitlab.example.com/acme/billing.git",
      token_env: "GITLAB_TOKEN",
      webhook_secret_env: "GITLAB_WEBHOOK_TOKEN",
      api_base_url: "https://gitlab.example.com/api/v4",
      enabled: true,
      indexed_main_sha: null,
      index_enabled: true,
      index_history_depth: null,
      index_max_snapshots: null,
      created_at: "2026-12-26T01:00:00Z",
      snapshot: {
        latest_sha: null,
        latest_built_at: null,
        snapshot_count: 0,
        schema_version: null,
        embedding_schema_version: null,
        has_embeddings: false,
        embedding_warning: null,
        rebuilding: true,
        last_error: "git fetch timed out",
      },
    },
  ],
};

async function withSessionCookie(fn: (cookie: string) => Promise<void>) {
  const prevToken = process.env.FACTORY_API_TOKEN;
  const prevSecret = process.env.CONSOLE_SESSION_SECRET;
  process.env.FACTORY_API_TOKEN = "test-api-token";
  process.env.CONSOLE_SESSION_SECRET = "test-session-secret-at-least-32-chars";
  try {
    const setCookie = await createOperatorSessionCookie("ops@eidos");
    await fn(setCookie.split(";")[0] ?? "");
  } finally {
    if (prevToken === undefined) delete process.env.FACTORY_API_TOKEN;
    else process.env.FACTORY_API_TOKEN = prevToken;
    if (prevSecret === undefined) delete process.env.CONSOLE_SESSION_SECRET;
    else process.env.CONSOLE_SESSION_SECRET = prevSecret;
  }
}

describe("Remote Index Mode, Setup Wizard, Console Layout & SCR-REMOTE-INDEX", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("supports index_only mode in Setup Wizard without LLM provider/model and redirects to /index", async () => {
    await withSessionCookie(async (cookie) => {
      // setupLoader redirects completed index_only instance straight to /index
      vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            setup_completed: true,
            deployment_mode: "index_only",
            index_service_configured: true,
            repo_count: 1,
            provider_count: 0,
            agent_count: 0,
            allowed_secret_envs_restricted: false,
            max_concurrency_ceiling: null,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );
      let caught: unknown;
      try {
        await setupLoader({
          request: new Request("http://console.local/setup", { headers: { Cookie: cookie } }),
          params: {},
          context: {},
        } as never);
      } catch (err) {
        caught = err;
      }
      expect(caught).toBeInstanceOf(Response);
      expect((caught as Response).status).toBe(302);
      expect((caught as Response).headers.get("Location")).toBe("/index");

      // SetupWizardPage pre-selects index_only and omits provider/model inputs
      const user = userEvent.setup();
      let capturedFields: Record<string, string> = {};
      const SetupStub = createRoutesStub([
        {
          path: "/setup",
          Component: SetupWizardPage,
          HydrateFallback: () => null,
          loader: () => ({
            actor: "ops@eidos",
            status: {
              setup_completed: false,
              deployment_mode: "index_only" as const,
              index_service_configured: true,
              repo_count: 0,
              provider_count: 0,
              agent_count: 0,
              allowed_secret_envs_restricted: false,
              max_concurrency_ceiling: null,
            },
            allowedSecrets: {
              restricted: false,
              allowed_env_names: [],
              max_concurrency_ceiling: null,
            },
          }),
          action: async ({ request }) => {
            const fd = await request.formData();
            const out: Record<string, string> = {};
            for (const [k, v] of fd.entries()) out[k] = String(v);
            capturedFields = out;
            return { error: "submitted-ok" };
          },
        },
      ]);

      render(<SetupStub initialEntries={["/setup"]} />);
      expect(await screen.findByLabelText(/Remote Index Only/i)).toBeChecked();
      // LLM provider/model inputs are completely absent in index_only mode
      expect(screen.queryByLabelText("Provider Name")).not.toBeInTheDocument();
      expect(screen.queryByLabelText("API Key Env Var Name")).not.toBeInTheDocument();
      expect(screen.queryByLabelText("Default Model")).not.toBeInTheDocument();

      await user.type(screen.getByLabelText("Repository Slug"), "acme/payments");
      await user.click(screen.getByRole("button", { name: "Continue" }));

      // Step 2 shows optional index settings
      await user.type(
        screen.getByLabelText(/Public Index URL/i),
        "https://index.acme.internal",
      );
      await user.click(screen.getByLabelText(/Enable Harrier ONNX embeddings/i));
      await user.click(screen.getByRole("button", { name: "Continue" }));

      // Step 3 Review & Launch
      expect(screen.getByText(/Remote Index Only \(index_only\)/i)).toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: /Complete Setup/i }));
      expect(await screen.findByText("submitted-ok")).toBeInTheDocument();
      expect(capturedFields.deployment_mode).toBe("index_only");
      expect(capturedFields.repo_slug).toBe("acme/payments");
      expect(capturedFields.public_url).toBe("https://index.acme.internal");
      expect(capturedFields.enable_embeddings).toBe("on");
      expect(capturedFields.provider_name).toBeUndefined();
      expect(capturedFields.model).toBeUndefined();

      // Real setupAction posts deployment_mode: "index_only" without provider/model and redirects to /index
      let postedBody: Record<string, unknown> | null = null;
      vi.spyOn(globalThis, "fetch").mockImplementation(async (_input, init) => {
        postedBody = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        return new Response(JSON.stringify({ setup_completed: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      });
      const fd = new FormData();
      fd.set("deployment_mode", "index_only");
      fd.set("factory_name", "Acme Remote Index");
      fd.set("repo_slug", "acme/payments");
      fd.set("forge", "github");
      fd.set("default_branch", "main");
      fd.set("index_enabled_present", "1");
      fd.set("index_enabled", "on");
      fd.set("enable_embeddings", "on");
      fd.set("public_url", "https://index.acme.internal");
      fd.set("poll_interval_seconds", "120");
      fd.set("history_depth", "400");
      fd.set("max_snapshots", "6");

      const res = await setupAction({
        request: new Request("http://console.local/setup", {
          method: "POST",
          headers: { Cookie: cookie },
          body: fd,
        }),
        params: {},
        context: {},
      } as never);
      expect((res as Response).status).toBe(302);
      expect((res as Response).headers.get("Location")).toBe("/index");
      expect(postedBody).toEqual({
        factory_name: "Acme Remote Index",
        deployment_mode: "index_only",
        repository: {
          slug: "acme/payments",
          forge: "github",
          default_branch: "main",
          clone_url: null,
          token_env: null,
          webhook_secret_env: null,
          index_enabled: true,
        },
        remote_index_config: {
          enable_embeddings: true,
          history_depth: 400,
          max_snapshots: 6,
          poll_interval_seconds: 120,
          public_url: "https://index.acme.internal",
        },
      });

      // Rejects invalid deployment_mode and invalid poll_interval_seconds with 400
      const badModeFd = new FormData();
      badModeFd.set("deployment_mode", "invalid");
      badModeFd.set("repo_slug", "acme/payments");
      const badModeRes = await setupAction({
        request: new Request("http://console.local/setup", {
          method: "POST",
          headers: { Cookie: cookie },
          body: badModeFd,
        }),
        params: {},
        context: {},
      } as never);
      expect((badModeRes as Response).status).toBe(400);

      const badPollFd = new FormData();
      badPollFd.set("deployment_mode", "index_only");
      badPollFd.set("repo_slug", "acme/payments");
      badPollFd.set("poll_interval_seconds", "999999");
      const badPollRes = await setupAction({
        request: new Request("http://console.local/setup", {
          method: "POST",
          headers: { Cookie: cookie },
          body: badPollFd,
        }),
        params: {},
        context: {},
      } as never);
      expect((badPollRes as Response).status).toBe(400);
    });
  });

  it("adapts ConsoleLayout navigation, subscribes remote_index_updated SSE, and redirects / to /index in index_only mode", async () => {
    expect(SSE_MUTATION_EVENTS).toContain("remote_index_updated");

    // Verify mission-control loader redirects / -> /index in index_only mode
    await withSessionCookie(async (cookie) => {
      vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            setup_completed: true,
            deployment_mode: "index_only",
            index_service_configured: true,
            repo_count: 1,
            provider_count: 0,
            agent_count: 0,
            allowed_secret_envs_restricted: false,
            max_concurrency_ceiling: null,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );
      let mcRedirect: unknown;
      try {
        await missionControlLoader({
          request: new Request("http://console.local/", { headers: { Cookie: cookie } }),
          params: {},
          context: {},
        } as never);
      } catch (err) {
        mcRedirect = err;
      }
      expect(mcRedirect).toBeInstanceOf(Response);
      expect((mcRedirect as Response).status).toBe(302);
      expect((mcRedirect as Response).headers.get("Location")).toBe("/index");

      // Verify layoutLoader is resilient in index_only mode (never calls /v1/agents, tolerates minimal overview/config)
      const fetchedUrls: string[] = [];
      vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
        const url = String(input);
        fetchedUrls.push(url);
        if (url.endsWith("/v1/setup/status")) {
          return new Response(
            JSON.stringify({
              setup_completed: true,
              deployment_mode: "index_only",
              index_service_configured: true,
              repo_count: 1,
              provider_count: 0,
              agent_count: 0,
              allowed_secret_envs_restricted: false,
              max_concurrency_ceiling: null,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response(JSON.stringify({ error: "minimal mode" }), { status: 503 });
      });

      const loaded = await layoutLoader({
        request: new Request("http://console.local/index", { headers: { Cookie: cookie } }),
        params: {},
        context: {},
      } as never);
      expect(loaded.deploymentMode).toBe("index_only");
      expect(loaded.indexServiceConfigured).toBe(true);
      expect(loaded.backendError).toBeNull();
      expect(fetchedUrls.some((u) => u.endsWith("/v1/agents"))).toBe(false);
    });

    // Mock EventSource to verify SSE registration of remote_index_updated
    const registeredEvents: string[] = [];
    class FakeEventSource {
      onopen: (() => void) | null = null;
      onerror: (() => void) | null = null;
      constructor(_url: string) {}
      addEventListener(type: string, _cb: () => void) {
        registeredEvents.push(type);
      }
      close() {}
    }
    const prevEventSource = globalThis.EventSource;
    globalThis.EventSource = FakeEventSource as unknown as typeof EventSource;

    try {
      const IndexOnlyLayoutStub = createRoutesStub([
        {
          path: "/",
          Component: ConsoleLayout,
          HydrateFallback: () => null,
          loader: () => ({
            actor: "ops@eidos",
            overview: null,
            config: null,
            agents: [],
            setupCompleted: true,
            deploymentMode: "index_only" as const,
            indexServiceConfigured: true,
            backendError: null,
            externalLinks: { temporalUiUrl: "http://temporal:8233", eidosPortalUrl: null },
          }),
          children: [
            {
              path: "index",
              Component: () => <div>Index Child View</div>,
            },
          ],
        },
      ]);

      const { unmount } = render(<IndexOnlyLayoutStub initialEntries={["/index"]} />);
      expect(await screen.findByText("Index Child View")).toBeInTheDocument();
      expect(screen.getByTestId("sidebar-mode-badge")).toHaveTextContent("Remote Index Only");
      expect(screen.getByRole("link", { name: /Remote Index/i })).toHaveAttribute("href", "/index");
      expect(screen.getByRole("link", { name: /Audit & Settings/i })).toHaveAttribute("href", "/audit");
      expect(screen.queryByRole("link", { name: /Mission Control/i })).not.toBeInTheDocument();
      expect(screen.queryByRole("link", { name: /Approval Inbox/i })).not.toBeInTheDocument();
      expect(screen.queryByRole("link", { name: /Tickets Queue/i })).not.toBeInTheDocument();
      expect(screen.queryByRole("link", { name: /Conflict Graph/i })).not.toBeInTheDocument();
      expect(screen.queryByRole("link", { name: /Wave Merge Queue/i })).not.toBeInTheDocument();
      expect(screen.queryByRole("link", { name: /Agents & Runtime/i })).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: /New Ticket/i })).not.toBeInTheDocument();
      expect(screen.queryByRole("link", { name: /Temporal UI/i })).not.toBeInTheDocument();
      expect(registeredEvents).toContain("remote_index_updated");
      unmount();

      // In full mode, Remote Index link appears alongside full-factory links and New Ticket CTA
      const FullLayoutStub = createRoutesStub([
        {
          path: "/",
          Component: ConsoleLayout,
          HydrateFallback: () => null,
          loader: () => ({
            actor: "ops@eidos",
            overview: null,
            config: null,
            agents: [],
            setupCompleted: true,
            deploymentMode: "full" as const,
            indexServiceConfigured: true,
            backendError: null,
            externalLinks: { temporalUiUrl: null, eidosPortalUrl: null },
          }),
          children: [
            {
              path: "index",
              Component: () => <div>Full Index Child</div>,
            },
          ],
        },
      ]);

      render(<FullLayoutStub initialEntries={["/index"]} />);
      expect(await screen.findByText("Full Index Child")).toBeInTheDocument();
      expect(screen.queryByTestId("sidebar-mode-badge")).not.toBeInTheDocument();
      expect(screen.getByRole("link", { name: /Remote Index/i })).toHaveAttribute("href", "/index");
      expect(screen.getByRole("link", { name: /Mission Control/i })).toBeInTheDocument();
      expect(screen.getByRole("button", { name: /New Ticket/i })).toBeInTheDocument();
    } finally {
      globalThis.EventSource = prevEventSource;
    }
  });

  it("renders SCR-REMOTE-INDEX status strip, multi-repo table, snippets, copy actions, and repo management", async () => {
    // Verify snippet schema matches real mchawa/eidos eidos.yaml contract
    const yaml = buildEidosYamlSnippet("https://index.acme.internal/", 7);
    expect(yaml).toContain('remote_url: "https://index.acme.internal"');
    expect(yaml).toContain("repo_id: 7");
    expect(yaml).toContain("remote_embed_docs: false");
    expect(yaml).not.toContain("index.remote.url");
    expect(buildEidosYamlSnippet(null, null)).toContain('remote_url: "http://localhost:8081"');
    // Quotes, backslashes, and newlines cannot break out of YAML double-quoted string
    const hostileYaml = buildEidosYamlSnippet(
      'https://index.acme.internal/a"b\\c\n  injected: true',
      7,
    );
    expect(hostileYaml).toContain(
      '    remote_url: "https://index.acme.internal/a\\"b\\\\c\\n  injected: true"',
    );
    expect(hostileYaml.split("\n")).toHaveLength(8);
    expect(buildDeveloperPullSnippet()).toContain('export EIDOS_INDEX_REMOTE_TOKEN="<INDEX_READ_TOKEN>"');
    expect(buildDeveloperPullSnippet()).toContain("eidos index pull");

    const user = userEvent.setup();
    const writeTextMock = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: writeTextMock },
      configurable: true,
    });

    const submittedIntents: Array<Record<string, string>> = [];
    const RemoteIndexStub = createRoutesStub([
      {
        path: "/index",
        Component: RemoteIndexPage,
        HydrateFallback: () => null,
        loader: () => ({
          remoteIndex: SAMPLE_REMOTE_INDEX,
          allowedSecrets: {
            restricted: false,
            allowed_env_names: [],
            max_concurrency_ceiling: null,
          },
          serverNowMs: Date.parse("2026-12-26T20:10:00Z"),
        }),
        action: async ({ request }) => {
          const fd = await request.formData();
          const obj: Record<string, string> = {};
          for (const [k, v] of fd.entries()) obj[k] = String(v);
          submittedIntents.push(obj);
          return { ok: true, message: `Handled ${obj.intent}` };
        },
      },
    ]);

    render(<RemoteIndexStub initialEntries={["/index"]} />);
    expect(await screen.findByText("Remote Index & Snapshots")).toBeInTheDocument();
    expect(screen.getByTestId("remote-index-mode-badge")).toHaveTextContent("Remote Index Only");
    expect(screen.getByText("reachable")).toBeInTheDocument();
    expect(screen.getByText("ready")).toBeInTheDocument();
    expect(screen.getByText(/\/var\/lib\/eidos\/models/)).toBeInTheDocument();

    // Multi-repo table shows short 8-char SHA with full SHA title, env refs, badges, and last_error
    const shaEl = screen.getByText("abcdef12");
    expect(shaEl).toHaveAttribute("title", "abcdef1234567890abcdef1234567890abcdef12");
    expect(screen.getByText("embeddings")).toBeInTheDocument();
    expect(screen.getByText("rebuilding")).toBeInTheDocument();
    expect(screen.getByText("git fetch timed out")).toBeInTheDocument();
    expect(screen.getByText("token: GITHUB_TOKEN")).toBeInTheDocument();
    expect(screen.getByText("webhook: GITHUB_WEBHOOK_SECRET")).toBeInTheDocument();

    // Developer snippet switches repo_id when changing Target Repository selector
    expect(document.getElementById("snippet-eidos-yaml")?.textContent).toContain("repo_id: 1");
    await user.selectOptions(screen.getByLabelText("Target Repository"), "2");
    expect(document.getElementById("snippet-eidos-yaml")?.textContent).toContain("repo_id: 2");
    expect(screen.getByText("https://index.acme.internal/webhooks/github")).toBeInTheDocument();
    expect(screen.getByText("https://index.acme.internal/webhooks/gitlab")).toBeInTheDocument();

    // Copy button writes snippet to clipboard and updates live status region
    await user.click(screen.getByRole("button", { name: "Copy eidos/eidos.yaml snippet" }));
    await waitFor(() => {
      expect(writeTextMock).toHaveBeenCalledWith(
        expect.stringContaining("repo_id: 2"),
      );
    });
    expect(screen.getByText("Copied")).toBeInTheDocument();

    // Trigger Sync Now
    await user.click(screen.getByRole("button", { name: /Sync Now/i }));
    await waitFor(() => {
      expect(submittedIntents.some((s) => s.intent === "sync_now")).toBe(true);
    });

    // Trigger Rebuild Now on repo #1 (repo #2 is already rebuilding so its button is disabled)
    expect(document.getElementById("rebuild-repo-2-btn")).toBeDisabled();
    await user.click(document.getElementById("rebuild-repo-1-btn")!);
    await waitFor(() => {
      expect(
        submittedIntents.some((s) => s.intent === "rebuild_repo" && s.repo_id === "1"),
      ).toBe(true);
    });

    // Open Add Repository sheet, switch forge to gitlab, and submit save_repo
    await user.click(screen.getByRole("button", { name: /Add Repository/i }));
    const dialog = await screen.findByRole("dialog");
    await user.selectOptions(within(dialog).getByLabelText("Git Forge"), "gitlab");
    expect(within(dialog).getByLabelText("Git Token Env Var Name")).toHaveValue("GITLAB_TOKEN");
    expect(within(dialog).getByLabelText("Webhook Secret Env Var Name")).toHaveValue(
      "GITLAB_WEBHOOK_TOKEN",
    );
    await user.type(within(dialog).getByLabelText(/Repository Slug/i), "acme/search");
    await user.type(within(dialog).getByLabelText(/History Depth Override/i), "150");
    await user.click(within(dialog).getByRole("button", { name: "Register Repository" }));
    await waitFor(() => {
      expect(
        submittedIntents.some(
          (s) =>
            s.intent === "save_repo" &&
            s.slug === "acme/search" &&
            s.index_history_depth === "150" &&
            s.index_enabled === "on",
        ),
      ).toBe(true);
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });

    // Edit existing repository via RepoEditorSheet
    await user.click(screen.getByRole("button", { name: "Edit repository acme/payments" }));
    const editDialog = await screen.findByRole("dialog");
    expect(within(editDialog).getByLabelText(/Repository Slug/i)).toHaveAttribute("readonly");
    await user.click(within(editDialog).getByRole("button", { name: "Save Repository" }));
    await waitFor(() => {
      expect(
        submittedIntents.some((s) => s.intent === "save_repo" && s.repo_id === "1"),
      ).toBe(true);
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });

    // Delete repo requires AlertDialog confirmation
    await user.click(screen.getByRole("button", { name: "Delete repository acme/billing" }));
    const alertDlg = screen.getByRole("alertdialog");
    await user.click(within(alertDlg).getByRole("button", { name: "Delete Repository" }));
    await waitFor(() => {
      expect(
        submittedIntents.some((s) => s.intent === "delete_repo" && s.repo_id === "2"),
      ).toBe(true);
    });
  });

  it("displays unreachable alert when index-service is down and warns when settings sync fails", async () => {
    const UnreachableStub = createRoutesStub([
      {
        path: "/index",
        Component: RemoteIndexPage,
        HydrateFallback: () => null,
        loader: () => ({
          remoteIndex: {
            ...SAMPLE_REMOTE_INDEX,
            index_service_reachable: false,
            index_service_error: "Connection refused on :8081",
          },
          allowedSecrets: {
            restricted: false,
            allowed_env_names: [],
            max_concurrency_ceiling: null,
          },
          serverNowMs: Date.parse("2026-12-26T20:10:00Z"),
        }),
      },
    ]);
    render(<UnreachableStub initialEntries={["/index"]} />);
    expect(await screen.findByText(/Index Service Unreachable:/i)).toBeInTheDocument();
    expect(screen.getAllByText(/Connection refused on :8081/i).length).toBeGreaterThanOrEqual(1);

    await withSessionCookie(async (cookie) => {
      vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            deployment_mode: "index_only",
            settings: SAMPLE_REMOTE_INDEX.settings,
            sync: { synced: false, configured: true, error: "Index service unreachable." },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );
      const fd = new FormData();
      fd.set("intent", "update_settings");
      fd.set("history_depth", "500");
      fd.set("max_snapshots", "5");
      fd.set("poll_interval_seconds", "0");
      const warnRes = await remoteIndexAction({
        request: new Request("http://console.local/index", {
          method: "POST",
          headers: { Cookie: cookie },
          body: fd,
        }),
        params: {},
        context: {},
      } as never);
      expect(warnRes).toMatchObject({
        ok: true,
        warning: expect.stringContaining("Index service unreachable."),
      });
    });
  });

  it("executes remoteIndexLoader and remoteIndexAction mutations and enforces 400 validation", async () => {
    await withSessionCookie(async (cookie) => {
      const captured: Array<{ url: string; method: string; body: Record<string, unknown> }> = [];
      vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
        const url = String(input);
        const method = String(init?.method ?? "GET");
        const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {};
        captured.push({ url, method, body });

        if (url.endsWith("/v1/remote-index")) {
          return new Response(JSON.stringify(SAMPLE_REMOTE_INDEX), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        if (url.endsWith("/v1/secrets/allowed")) {
          return new Response(
            JSON.stringify({ restricted: false, allowed_env_names: [], max_concurrency_ceiling: null }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.endsWith("/v1/remote-index/settings")) {
          return new Response(
            JSON.stringify({
              deployment_mode: "index_only",
              settings: SAMPLE_REMOTE_INDEX.settings,
              sync: { synced: true, configured: true, error: null },
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.endsWith("/v1/remote-index/sync")) {
          return new Response(JSON.stringify({ synced: true }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        if (url.includes("/rebuild")) {
          return new Response(
            JSON.stringify({ status: "queued", repo_id: 1, requested_sha: null, manifest: null }),
            { status: 202, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response(JSON.stringify({ id: 3, deleted: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      });

      const loaded = await remoteIndexLoader({
        request: new Request("http://console.local/index", { headers: { Cookie: cookie } }),
        params: {},
        context: {},
      } as never);
      expect(loaded.remoteIndex.repos).toHaveLength(2);

      const postIntent = async (fields: Record<string, string>) => {
        const fd = new FormData();
        for (const [k, v] of Object.entries(fields)) fd.set(k, v);
        return remoteIndexAction({
          request: new Request("http://console.local/index", {
            method: "POST",
            headers: { Cookie: cookie },
            body: fd,
          }),
          params: {},
          context: {},
        } as never);
      };

      const syncRes = await postIntent({ intent: "sync_now" });
      expect(syncRes).toMatchObject({ ok: true });

      const settingsRes = await postIntent({
        intent: "update_settings",
        enable_embeddings: "on",
        history_depth: "300",
        max_snapshots: "7",
        poll_interval_seconds: "60",
        public_url: "https://index.acme.com",
        deployment_mode: "index_only",
      });
      expect(settingsRes).toMatchObject({ ok: true });

      const rebuildRes = await postIntent({
        intent: "rebuild_repo",
        repo_id: "1",
        branch: "main",
      });
      expect(rebuildRes).toMatchObject({ ok: true });

      const createRes = await postIntent({
        intent: "save_repo",
        slug: "acme/api",
        forge: "github",
        default_branch: "main",
        enabled: "on",
        index_enabled: "on",
        index_history_depth: "200",
        index_max_snapshots: "4",
      });
      expect(createRes).toMatchObject({ ok: true });

      const updateRes = await postIntent({
        intent: "save_repo",
        repo_id: "1",
        slug: "acme/payments",
        forge: "github",
        default_branch: "main",
        enabled: "on",
        index_history_depth: "",
        index_max_snapshots: "",
      });
      expect(updateRes).toMatchObject({ ok: true });

      const deleteRes = await postIntent({ intent: "delete_repo", repo_id: "2" });
      expect(deleteRes).toMatchObject({ ok: true });

      // Validation errors return HTTP 400
      const badSettings = await postIntent({
        intent: "update_settings",
        history_depth: "0",
        max_snapshots: "5",
        poll_interval_seconds: "0",
      });
      expect((badSettings as Response).status).toBe(400);

      const badRepoDepth = await postIntent({
        intent: "save_repo",
        slug: "acme/bad",
        forge: "github",
        index_history_depth: "not-a-num",
      });
      expect((badRepoDepth as Response).status).toBe(400);

      const badRebuild = await postIntent({ intent: "rebuild_repo", repo_id: "abc" });
      expect((badRebuild as Response).status).toBe(400);

      const badIntent = await postIntent({ intent: "unknown" });
      expect((badIntent as Response).status).toBe(400);

      expect(
        captured.find((c) => c.url.endsWith("/v1/remote-index/settings"))?.body,
      ).toEqual({
        enable_embeddings: true,
        history_depth: 300,
        max_snapshots: 7,
        poll_interval_seconds: 60,
        public_url: "https://index.acme.com",
        deployment_mode: "index_only",
      });
      expect(
        captured.find((c) => c.url.endsWith("/v1/repos") && c.method === "POST")?.body,
      ).toMatchObject({
        slug: "acme/api",
        index_enabled: true,
        index_history_depth: 200,
        index_max_snapshots: 4,
      });
      expect(
        captured.find((c) => c.url.endsWith("/v1/repos/1") && c.method === "PUT")?.body,
      ).toMatchObject({
        index_enabled: false,
        index_history_depth: null,
        index_max_snapshots: null,
      });
    });
  });
});
