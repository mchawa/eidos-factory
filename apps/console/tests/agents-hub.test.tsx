import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createRoutesStub } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AllocationSimulator } from "../app/components/AllocationSimulator";
import { RevisionHistorySheet } from "../app/components/RevisionHistorySheet";
import { SubmitTicketDrawer } from "../app/components/SubmitTicketDrawer";
import { createOperatorSessionCookie } from "../app/lib/session.server";
import AgentsHubPage, { action as agentsAction } from "../app/routes/agents";
import { loader as layoutLoader } from "../app/routes/console-layout";
import SetupWizardPage, { action as setupAction, loader as setupLoader } from "../app/routes/setup";
import { action as ticketsAction } from "../app/routes/tickets";
import type { AgentProfileRecord, ManagedRepoRecord } from "../app/lib/types";

const SAMPLE_REPO: ManagedRepoRecord = {
  id: 1,
  slug: "acme/app",
  forge: "github",
  default_branch: "main",
  clone_url: "https://github.com/acme/app.git",
  token_env: "GITHUB_TOKEN",
  webhook_secret_env: "GITHUB_WEBHOOK_SECRET",
  api_base_url: null,
  enabled: true,
  indexed_main_sha: null,
  created_at: "2026-12-26T00:00:00Z",
};

const SAMPLE_AGENTS: AgentProfileRecord[] = [
  {
    id: 10,
    slug: "sec-reviewer",
    display_name: "Security Reviewer",
    role: "reviewer",
    harness_name: "opencode",
    provider_name: "anthropic",
    model: "claude-sonnet-4-6",
    max_concurrent_runs: 2,
    prompt_body: "Audit carefully.",
    allowed_builtins: ["read_file"],
    allowed_tool_kinds: ["read"],
    mcps: [],
    has_mutating_warning: false,
    active_runs: 1,
    utilization: 0.5,
    version: 2,
    enabled: true,
    created_at: "2026-12-26T00:00:00Z",
    updated_at: "2026-12-26T00:00:00Z",
  },
  {
    id: 11,
    slug: "fast-builder",
    display_name: "Fast Builder",
    role: "builder",
    harness_name: "goose",
    provider_name: "openai",
    model: "gpt-5",
    max_concurrent_runs: 4,
    prompt_body: "Build cleanly.",
    allowed_builtins: ["read_file", "edit_file"],
    allowed_tool_kinds: ["read", "edit"],
    mcps: [],
    has_mutating_warning: false,
    active_runs: 0,
    utilization: 0,
    version: 1,
    enabled: true,
    created_at: "2026-12-26T00:00:00Z",
    updated_at: "2026-12-26T00:00:00Z",
  },
];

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

describe("Delta 3 Operator Console Setup, Agents Hub & Auto Dispatch", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  // INV-CONSOLE-WEB-SETUP-REDIRECT
  it("test_setup_wizard_redirect_and_completion", async () => {
    await withSessionCookie(async (cookie) => {
      const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
        const url = String(input);
        if (url.endsWith("/v1/setup/status")) {
          return new Response(
            JSON.stringify({
              setup_completed: false,
              repo_count: 0,
              provider_count: 0,
              agent_count: 4,
              allowed_secret_envs_restricted: false,
              max_concurrency_ceiling: 1000,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response(JSON.stringify({}), { status: 404 });
      });

      // Layout redirects to /setup when setup_completed is false
      let caughtLayout: unknown;
      try {
        await layoutLoader({
          request: new Request("http://console.local/", { headers: { Cookie: cookie } }),
          params: {},
          context: {},
        } as never);
      } catch (err) {
        caughtLayout = err;
      }
      expect(caughtLayout).toBeInstanceOf(Response);
      expect((caughtLayout as Response).status).toBe(302);
      expect((caughtLayout as Response).headers.get("Location")).toBe("/setup");

      // /setup redirects back to / once setup_completed is true
      fetchMock.mockImplementation(async () =>
        new Response(
          JSON.stringify({
            setup_completed: true,
            repo_count: 1,
            provider_count: 1,
            agent_count: 4,
            allowed_secret_envs_restricted: false,
            max_concurrency_ceiling: 1000,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );
      let caughtSetup: unknown;
      try {
        await setupLoader({
          request: new Request("http://console.local/setup", { headers: { Cookie: cookie } }),
          params: {},
          context: {},
        } as never);
      } catch (err) {
        caughtSetup = err;
      }
      expect(caughtSetup).toBeInstanceOf(Response);
      expect((caughtSetup as Response).status).toBe(302);
      expect((caughtSetup as Response).headers.get("Location")).toBe("/");

      // SetupWizardPage uses noValidate + inline step checks (no hidden required inputs blocking submit)
      const user = userEvent.setup();
      const SetupStub = createRoutesStub([
        {
          path: "/setup",
          Component: SetupWizardPage,
          HydrateFallback: () => null,
          loader: () => ({
            actor: "ops@eidos",
            status: {
              setup_completed: false,
              repo_count: 0,
              provider_count: 0,
              agent_count: 4,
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
            return { error: `received:${String(fd.get("repo_slug"))}` };
          },
        },
      ]);
      render(<SetupStub initialEntries={["/setup"]} />);
      expect(await screen.findByText("Factory Setup Wizard")).toBeInTheDocument();
      const formEl = document.querySelector("form");
      expect(formEl).toHaveAttribute("novalidate");
      expect(await screen.findByText("Ceiling 5000 (default)")).toBeInTheDocument();
      // Direct step-pill jump validates Step 1 before advancing
      await user.click(screen.getByRole("button", { name: "3. Review & Launch" }));
      expect(await screen.findByText(/owner\/name/i)).toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "Continue" }));
      expect(await screen.findByText(/owner\/name/i)).toBeInTheDocument();
      await user.selectOptions(screen.getByLabelText("Git Forge"), "bare_git");
      expect(screen.getByLabelText("Forge Token Env Var Name")).toHaveValue("");
      expect(screen.getByLabelText("Webhook Secret Env Var Name")).toHaveValue("");
      await user.type(screen.getByLabelText("Repository Slug"), "acme/app");
      await user.click(screen.getByRole("button", { name: "Continue" }));
      // Step 2 passes with max_concurrency_ceiling: null (default 5000) and default 20 runs
      await user.click(screen.getByRole("button", { name: "Continue" }));
      await user.click(screen.getByRole("button", { name: /Complete Setup/i }));
      expect(await screen.findByText("received:acme/app")).toBeInTheDocument();

      // Real setupAction posts to /v1/setup/complete and rejects malformed slug
      const badFd = new FormData();
      badFd.set("repo_slug", "invalid-no-slash");
      badFd.set("provider_name", "openai");
      badFd.set("api_key_env", "OPENAI_API_KEY");
      badFd.set("model", "gpt-5");
      const badRes = await setupAction({
        request: new Request("http://console.local/setup", {
          method: "POST",
          headers: { Cookie: cookie },
          body: badFd,
        }),
        params: {},
        context: {},
      } as never);
      expect((badRes as Response).status).toBe(400);

      let setupPayload: Record<string, unknown> | null = null;
      fetchMock.mockImplementation(async (_input, init) => {
        setupPayload = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        return new Response(JSON.stringify({ setup_completed: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      });
      const okFd = new FormData();
      okFd.set("repo_slug", "acme/app");
      okFd.set("forge", "github");
      okFd.set("provider_name", "openai");
      okFd.set("api_key_env", "OPENAI_API_KEY");
      okFd.set("model", "gpt-5");
      const okRes = await setupAction({
        request: new Request("http://console.local/setup", {
          method: "POST",
          headers: { Cookie: cookie },
          body: okFd,
        }),
        params: {},
        context: {},
      } as never);
      expect((okRes as Response).status).toBe(302);
      expect((okRes as Response).headers.get("Location")).toBe("/agents?tab=agents");
      expect(setupPayload).toMatchObject({ model: "gpt-5" });
    });
  });

  // INV-CONSOLE-WEB-AUTO-DISPATCH
  it("test_submit_drawer_auto_dispatch_and_overrides", async () => {
    const user = userEvent.setup();
    const submitted: Record<string, string>[] = [];
    const onClose = vi.fn();

    const Stub = createRoutesStub([
      {
        path: "/",
        Component: () => (
          <SubmitTicketDrawer
            onClose={onClose}
            repos={[SAMPLE_REPO]}
            config={null}
            agents={SAMPLE_AGENTS}
          />
        ),
      },
      {
        path: "/tickets",
        action: async ({ request }) => {
          const fd = await request.formData();
          const obj: Record<string, string> = {};
          for (const [k, v] of fd.entries()) obj[k] = String(v);
          submitted.push(obj);
          return { ok: true, ticket_id: 99, workflow_id: "wf-99" };
        },
      },
    ]);

    render(<Stub initialEntries={["/"]} />);
    expect(screen.getByLabelText(/Agent & Provider Routing/i)).toHaveValue("auto");
    // Manual provider/model inputs hidden by default in Auto mode
    expect(screen.queryByLabelText(/Model Provider Queue/i)).not.toBeInTheDocument();

    await user.type(screen.getByLabelText("Ticket Title"), "Harden auth middleware");
    expect(screen.getByLabelText(/Domain Tag/i)).toHaveAttribute("maxLength", "80");
    expect(screen.getByLabelText(/Priority/i)).toHaveValue(100);
    await user.type(screen.getByLabelText(/Domain Tag/i), "auth");
    await user.type(screen.getByLabelText(/Labels/i), "security, urgent");
    await user.click(screen.getByText(/Per-stage agent overrides/i));
    const reviewSelect = screen.getByLabelText(/review \(reviewer\)/i);
    await user.selectOptions(reviewSelect, "10");

    await user.click(screen.getByRole("button", { name: /Dispatch Ticket/i }));
    await waitFor(() => {
      expect(submitted).toHaveLength(1);
    });
    expect(submitted[0]?.routing_mode).toBe("auto");
    expect(submitted[0]?.provider).toBeUndefined();
    expect(submitted[0]?.domain_tag).toBe("auth");
    expect(submitted[0]?.labels).toBe("security, urgent");
    expect(submitted[0]?.override_review).toBe("10");

    // Exercise real ticketsAction for Auto routing & manual missing-model 400
    await withSessionCookie(async (cookie) => {
      let forwardedTicket: Record<string, unknown> | null = null;
      vi.spyOn(globalThis, "fetch").mockImplementation(async (_input, init) => {
        forwardedTicket = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        return new Response(
          JSON.stringify({ ticket: { id: 42 }, workflow_id: "wf-42" }),
          { status: 202, headers: { "Content-Type": "application/json" } },
        );
      });
      const autoFd = new FormData();
      autoFd.set("intent", "create_ticket");
      autoFd.set("repo_id", "1");
      autoFd.set("title", "Auto routed ticket");
      autoFd.set("routing_mode", "auto");
      autoFd.set("domain_tag", "auth");
      autoFd.set("labels", "security, urgent");
      autoFd.set("override_review", "10");
      const autoRes = await ticketsAction({
        request: new Request("http://console.local/tickets", {
          method: "POST",
          headers: { Cookie: cookie },
          body: autoFd,
        }),
        params: {},
        context: {},
      } as never);
      expect(autoRes).toMatchObject({ ok: true, ticket_id: 42 });
      expect(forwardedTicket).not.toBeNull();
      expect((forwardedTicket as unknown as Record<string, unknown>).provider).toBeUndefined();
      expect((forwardedTicket as unknown as Record<string, unknown>).model).toBeUndefined();
      expect((forwardedTicket as unknown as Record<string, unknown>).domain_tag).toBe("auth");
      expect((forwardedTicket as unknown as Record<string, unknown>).labels).toEqual([
        "security",
        "urgent",
      ]);
      expect((forwardedTicket as unknown as Record<string, unknown>).agent_overrides).toEqual({
        review: 10,
      });

      const badManualFd = new FormData();
      badManualFd.set("intent", "create_ticket");
      badManualFd.set("title", "Manual missing model");
      badManualFd.set("routing_mode", "manual");
      badManualFd.set("provider", "openai");
      const badManualRes = await ticketsAction({
        request: new Request("http://console.local/tickets", {
          method: "POST",
          headers: { Cookie: cookie },
          body: badManualFd,
        }),
        params: {},
        context: {},
      } as never);
      expect((badManualRes as Response).status).toBe(400);
    });
  });

  it("renders AllocationSimulator preview results and RevisionHistorySheet diff + rollback", async () => {
    const user = userEvent.setup();
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/api/allocations/preview")) {
        return new Response(
          JSON.stringify({
            matches: {
              triage: { rule: null, agent: null },
              research: { rule: null, agent: null },
              plan: { rule: null, agent: null },
              build: {
                rule: { id: 3, priority: 10 },
                agent: SAMPLE_AGENTS[1],
              },
              review: {
                rule: { id: 4, priority: 1 },
                agent: SAMPLE_AGENTS[0],
              },
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/revisions")) {
        return new Response(
          JSON.stringify({
            items: [
              {
                id: 2,
                entity_kind: "agent",
                entity_id: 10,
                version: 2,
                snapshot: { slug: "sec-reviewer", model: "claude-sonnet-4-6" },
                change_summary: "Upgrade model",
                changed_by: "ops@eidos",
                created_at: "2026-12-26T00:00:00Z",
              },
              {
                id: 1,
                entity_kind: "agent",
                entity_id: 10,
                version: 1,
                snapshot: { slug: "sec-reviewer", model: "gpt-5-mini" },
                change_summary: "Initial seed",
                changed_by: "system",
                created_at: "2026-12-25T00:00:00Z",
              },
            ],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("{}", { status: 404 });
    });

    render(<AllocationSimulator repos={[SAMPLE_REPO]} />);
    await user.click(screen.getByRole("button", { name: /Simulate Allocation/i }));
    expect(await screen.findByText("sec-reviewer")).toBeInTheDocument();
    expect(screen.getByText("fast-builder")).toBeInTheDocument();

    const rollbacks: string[] = [];
    const onRollbackSuccess = vi.fn();
    const RevStub = createRoutesStub([
      {
        path: "/",
        Component: () => (
          <RevisionHistorySheet
            kind="agent"
            entityId={10}
            entityLabel="sec-reviewer"
            currentVersion={2}
            currentSnapshot={{ slug: "sec-reviewer", model: "claude-sonnet-4-6" }}
            onRollbackSuccess={onRollbackSuccess}
            onClose={() => {}}
          />
        ),
      },
      {
        path: "/agents",
        action: async ({ request }) => {
          const fd = await request.formData();
          rollbacks.push(`${fd.get("intent")}:${fd.get("entity_id")}:${fd.get("target_version")}`);
          return { ok: true, message: "Rolled back agent #10 to v1." };
        },
      },
    ]);
    render(<RevStub initialEntries={["/"]} />);
    expect(await screen.findByText("gpt-5-mini", { exact: false })).toBeInTheDocument();
    expect(screen.queryByText(/^slug$/)).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Rollback to v1/i }));
    const dlg = screen.getByRole("alertdialog");
    await user.click(within(dlg).getByRole("button", { name: "Confirm Rollback" }));
    await waitFor(() => {
      expect(rollbacks).toEqual(["rollback_agent:10:1"]);
      expect(onRollbackSuccess).toHaveBeenCalledWith("Rolled back agent #10 to v1.");
    });
  });

  it("validates agents action inputs, sends target_version on rollback, preserves api_base_url, and filters allocation agents by role", async () => {
    await withSessionCookie(async (cookie) => {
      const fd = new FormData();
      fd.set("intent", "save_agent");
      fd.set("max_concurrent_runs", "not-a-number");
      const res = await agentsAction({
        request: new Request("http://console.local/agents", {
          method: "POST",
          headers: { Cookie: cookie },
          body: fd,
        }),
        params: {},
        context: {},
      } as never);
      expect((res as Response).status).toBe(400);

      const captured: Array<{ url: string; method: string; body: Record<string, unknown> }> = [];
      vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
        captured.push({
          url: String(input),
          method: String(init?.method ?? "GET"),
          body: init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {},
        });
        return new Response(JSON.stringify({ id: 1 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      });

      const rbAgent = new FormData();
      rbAgent.set("intent", "rollback_agent");
      rbAgent.set("entity_id", "10");
      rbAgent.set("target_version", "1");
      await agentsAction({
        request: new Request("http://console.local/agents", {
          method: "POST",
          headers: { Cookie: cookie },
          body: rbAgent,
        }),
        params: {},
        context: {},
      } as never);

      const rbMcp = new FormData();
      rbMcp.set("intent", "rollback_mcp");
      rbMcp.set("entity_id", "7");
      rbMcp.set("target_version", "2");
      await agentsAction({
        request: new Request("http://console.local/agents", {
          method: "POST",
          headers: { Cookie: cookie },
          body: rbMcp,
        }),
        params: {},
        context: {},
      } as never);

      const repoFd = new FormData();
      repoFd.set("intent", "save_repo");
      repoFd.set("repo_id", "1");
      repoFd.set("slug", "acme/app");
      repoFd.set("forge", "gitlab");
      repoFd.set("api_base_url", "https://gitlab.internal/api/v4");
      repoFd.set("enabled", "on");
      await agentsAction({
        request: new Request("http://console.local/agents", {
          method: "POST",
          headers: { Cookie: cookie },
          body: repoFd,
        }),
        params: {},
        context: {},
      } as never);

      const allocFd = new FormData();
      allocFd.set("intent", "update_allocation");
      allocFd.set("rule_id", "3");
      allocFd.set("stage", "review");
      allocFd.set("agent_profile_id", "10");
      allocFd.set("priority", "5");
      allocFd.set("enabled", "on");
      await agentsAction({
        request: new Request("http://console.local/agents", {
          method: "POST",
          headers: { Cookie: cookie },
          body: allocFd,
        }),
        params: {},
        context: {},
      } as never);

      expect(captured[0]?.body).toEqual({ target_version: 1 });
      expect(captured[1]?.body).toEqual({ target_version: 2 });
      expect(captured[2]).toMatchObject({
        method: "PUT",
        body: { api_base_url: "https://gitlab.internal/api/v4" },
      });
      expect(captured[3]).toMatchObject({
        method: "PUT",
        body: { stage: "review", agent_profile_id: 10, priority: 5, enabled: true },
      });
    });

    // Verify Allocation Rules tab filters agent dropdown to stage role
    const user = userEvent.setup();
    const HubStub = createRoutesStub([
      {
        path: "/agents",
        Component: AgentsHubPage,
        loader: () => ({
          activeTab: "allocations" as const,
          agents: SAMPLE_AGENTS,
          mcps: [],
          providers: [],
          harnesses: [],
          allocations: [],
          repos: [SAMPLE_REPO],
          settings: {
            factory_name: "test",
            base_ref: "main",
            strict_drift: true,
            fail_on_warnings: false,
            protected_paths: [],
            allowed_egress_hosts: [],
            temporal_address: "temporal:7233",
            temporal_namespace: "default",
            temporal_task_queue: "factory",
            setup_completed: true,
            updated_at: "2026-12-26T00:00:00Z",
          },
          allowedSecrets: {
            restricted: false,
            allowed_env_names: [],
            max_concurrency_ceiling: 1000,
          },
          utilization: {
            max_concurrency_ceiling: 1000,
            providers: [],
            agents: [],
          },
        }),
      },
    ]);
    render(<HubStub initialEntries={["/agents?tab=allocations"]} />);
    const agentSelect = await screen.findByLabelText("Agent Profile");
    expect(within(agentSelect).getByText("fast-builder (builder)")).toBeInTheDocument();
    expect(within(agentSelect).queryByText("sec-reviewer (reviewer)")).not.toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Stage"), "review");
    const updatedSelect = screen.getByLabelText("Agent Profile");
    expect(within(updatedSelect).getByText("sec-reviewer (reviewer)")).toBeInTheDocument();
    expect(within(updatedSelect).queryByText("fast-builder (builder)")).not.toBeInTheDocument();

    // Verify SubmitTicketDrawer shows empty-provider fallback warning when providers is {}
    const EmptyProvStub = createRoutesStub([
      {
        path: "/",
        Component: () => (
          <SubmitTicketDrawer
            onClose={() => {}}
            repos={[SAMPLE_REPO]}
            config={{
              factory: { name: "f" },
              x_eidos: { providers: {} },
            } as never}
            agents={SAMPLE_AGENTS}
          />
        ),
      },
    ]);
    render(<EmptyProvStub initialEntries={["/"]} />);
    await user.selectOptions(screen.getByLabelText(/Agent & Provider Routing/i), "manual");
    expect(await screen.findByText(/No providers are configured yet/i)).toBeInTheDocument();
  });

  it("surfaces deleteFetcher 409 errors and lets rollback confirmation override prior banners", async () => {
    const user = userEvent.setup();
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      if (String(input).includes("/api/revisions")) {
        return new Response(
          JSON.stringify({
            items: [
              {
                id: 1,
                entity_kind: "agent",
                entity_id: 10,
                version: 1,
                snapshot: { slug: "sec-reviewer", model: "gpt-5-mini" },
                change_summary: "Initial",
                changed_by: "system",
                created_at: "2026-12-25T00:00:00Z",
              },
            ],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("{}", { status: 404 });
    });

    const HubBannerStub = createRoutesStub([
      {
        path: "/agents",
        Component: AgentsHubPage,
        HydrateFallback: () => null,
        loader: () => ({
          activeTab: "agents" as const,
          agents: SAMPLE_AGENTS,
          mcps: [],
          providers: [],
          harnesses: [],
          allocations: [],
          repos: [SAMPLE_REPO],
          settings: {
            factory_name: "test",
            base_ref: "main",
            strict_drift: true,
            fail_on_warnings: false,
            protected_paths: [],
            allowed_egress_hosts: [],
            temporal_address: "temporal:7233",
            temporal_namespace: "default",
            temporal_task_queue: "factory",
            setup_completed: true,
            updated_at: "2026-12-26T00:00:00Z",
          },
          allowedSecrets: {
            restricted: false,
            allowed_env_names: [],
            max_concurrency_ceiling: null,
          },
          utilization: {
            max_concurrency_ceiling: null,
            providers: [],
            agents: [],
          },
        }),
        action: async ({ request }) => {
          const fd = await request.formData();
          if (fd.get("intent") === "delete_agent") {
            return Response.json({ error: "Referenced by allocation rule" }, { status: 409 });
          }
          return { ok: true, message: "Rolled back sec-reviewer to v1." };
        },
      },
    ]);
    render(<HubBannerStub initialEntries={["/agents?tab=agents"]} />);
    expect(await screen.findByText(/Ceiling 5000 \(default\)/i)).toBeInTheDocument();

    // Trigger delete 409 error via deleteFetcher
    await user.click(screen.getByRole("button", { name: "Delete agent sec-reviewer" }));
    await user.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Delete Agent" }));
    expect(await screen.findByText("Referenced by allocation rule")).toBeInTheDocument();

    // Rollback confirmation replaces stale delete error banner
    await user.click(screen.getAllByRole("button", { name: /History/i })[0]!);
    await user.click(await screen.findByRole("button", { name: /Rollback to v1/i }));
    await user.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Confirm Rollback" }));
    expect(await screen.findByText("Rolled back sec-reviewer to v1.")).toBeInTheDocument();
    expect(screen.queryByText("Referenced by allocation rule")).not.toBeInTheDocument();
  });
});
