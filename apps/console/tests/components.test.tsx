import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createRoutesStub, MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";
import { ConfirmActionButton } from "../app/components/ConfirmActionButton";
import { LockContentionSvg } from "../app/components/LockContentionSvg";
import { StatusBadge } from "../app/components/StatusBadge";
import { SubmitTicketDrawer } from "../app/components/SubmitTicketDrawer";
import { WaveBisectTree } from "../app/components/WaveBisectTree";
import type { LockGraphPayload, WaveBatchItem } from "../app/lib/types";

describe("Operator Console visualization & interaction components", () => {
  it("renders StatusBadge with humanized state text", () => {
    render(<StatusBadge value="awaiting_spec_approval" />);
    expect(screen.getByText("awaiting spec approval")).toBeInTheDocument();
  });

  it("renders keyboard-accessible LockContentionSvg nodes with aria-pressed scope toggle", async () => {
    const user = userEvent.setup();
    const onSelectTicket = vi.fn();
    const graph: LockGraphPayload = {
      locks: [
        {
          repo_id: 1,
          ticket_id: 2,
          ticket_title: "Refactor repository",
          ticket_state: "building",
          dlt_id: "DLT-2026-008",
          pr_number: 102,
          scope_kind: "entity_direct",
          scope_key: "CMP-DB-REPOSITORY",
          operation: "modify",
          lock_state: "held",
          updated_at: new Date().toISOString(),
        },
        {
          repo_id: 1,
          ticket_id: 3,
          ticket_title: "Waiting task",
          ticket_state: "waiting_lock",
          dlt_id: null,
          pr_number: null,
          scope_kind: "entity_direct",
          scope_key: "CMP-DB-REPOSITORY",
          operation: "modify",
          lock_state: "declared",
          updated_at: new Date().toISOString(),
        },
      ],
      nodes: [
        { ticket_id: 2, title: "Refactor repository", state: "building", mode: "planned", dlt_id: "DLT-2026-008", pr_number: 102, role: "blocker" },
        { ticket_id: 3, title: "Waiting task", state: "waiting_lock", mode: "direct", dlt_id: null, pr_number: null, role: "waiting" },
      ],
      blocking_edges: [
        {
          repo_id: 1,
          blocked_ticket_id: 3,
          blocking_ticket_id: 2,
          scope_key: "CMP-DB-REPOSITORY",
          scope_kind: "entity_direct",
          blocked_operation: "modify",
          blocking_operation: "modify",
        },
      ],
      hot_entities: [
        { scope_key: "CMP-DB-REPOSITORY", scope_kind: "entity_direct", held_count: 1, waiting_count: 1, total_count: 2, ticket_ids: [2, 3] },
      ],
      summary: { active_lock_count: 2, held_count: 1, waiting_count: 1, blocking_edge_count: 1 },
    };

    render(<LockContentionSvg graph={graph} onSelectTicket={onSelectTicket} />);
    expect(screen.getByText(/HOLDING \/ BLOCKERS \(1\)/)).toBeInTheDocument();
    expect(screen.getByText(/CMP-DB-REPOSITORY/)).toBeInTheDocument();
    expect(screen.getByText(/WAITING TICKETS \(1\)/)).toBeInTheDocument();

    // Scope node toggles aria-pressed via keyboard Enter/Space
    const scopeBtn = screen.getByRole("button", { name: /Highlight scope CMP-DB-REPOSITORY/i });
    expect(scopeBtn).toHaveAttribute("aria-pressed", "false");
    scopeBtn.focus();
    await user.keyboard("{Enter}");
    expect(scopeBtn).toHaveAttribute("aria-pressed", "true");
    await user.keyboard(" ");
    expect(scopeBtn).toHaveAttribute("aria-pressed", "false");

    // Ticket nodes invoke callback via Enter
    const holderBtn = screen.getByRole("button", { name: /Inspect holding ticket #2/i });
    holderBtn.focus();
    await user.keyboard("{Enter}");
    expect(onSelectTicket).toHaveBeenCalledWith(2);
  });

  it("renders separate scope nodes when two repositories share a scope_key", () => {
    const multiRepoGraph: LockGraphPayload = {
      locks: [
        {
          repo_id: 1,
          ticket_id: 21,
          ticket_title: "Repo 1 edit",
          ticket_state: "building",
          dlt_id: null,
          pr_number: null,
          scope_kind: "entity_direct",
          scope_key: "CMP-SHARED",
          operation: "modify",
          lock_state: "held",
          updated_at: new Date().toISOString(),
        },
        {
          repo_id: 2,
          ticket_id: 22,
          ticket_title: "Repo 2 edit",
          ticket_state: "building",
          dlt_id: null,
          pr_number: null,
          scope_kind: "entity_direct",
          scope_key: "CMP-SHARED",
          operation: "modify",
          lock_state: "held",
          updated_at: new Date().toISOString(),
        },
      ],
      nodes: [
        { ticket_id: 21, title: "Repo 1 edit", state: "building", mode: "direct", dlt_id: null, pr_number: null, role: "holding" },
        { ticket_id: 22, title: "Repo 2 edit", state: "building", mode: "direct", dlt_id: null, pr_number: null, role: "holding" },
      ],
      blocking_edges: [],
      hot_entities: [
        { repo_id: 1, scope_key: "CMP-SHARED", scope_kind: "entity_direct", held_count: 1, waiting_count: 0, total_count: 1, ticket_ids: [21] },
        { repo_id: 2, scope_key: "CMP-SHARED", scope_kind: "entity_direct", held_count: 1, waiting_count: 0, total_count: 1, ticket_ids: [22] },
      ],
      summary: { active_lock_count: 2, held_count: 2, waiting_count: 0, blocking_edge_count: 0 },
    };

    render(<LockContentionSvg graph={multiRepoGraph} />);
    expect(screen.getByText(/CONTESTED SCOPES \(2\)/)).toBeInTheDocument();
    expect(screen.getAllByText("CMP-SHARED")).toHaveLength(2);
  });

  it("renders WaveBisectTree isolating failing culprit PRs and labeling depth-limited groups accurately", () => {
    const batch: WaveBatchItem = {
      id: 1,
      repo_id: 1,
      repo_slug: "mchawa/eidos-factory",
      wave_branch: "factory/wave-1",
      state: "bisecting",
      ticket_ids: [10, 11, 12],
      tickets: [
        { ticket_id: 10, title: "Clean PR A", state: "merged", dlt_id: "DLT-1", pr_number: 10, missed_conflict: false },
        { ticket_id: 11, title: "Clean PR B", state: "merged", dlt_id: "DLT-2", pr_number: 11, missed_conflict: false },
        { ticket_id: 12, title: "Culprit PR C", state: "failed", dlt_id: "DLT-3", pr_number: 12, missed_conflict: true },
      ],
      created_at: new Date().toISOString(),
      merged_at: null,
    };

    const { rerender } = render(
      <MemoryRouter>
        <WaveBisectTree batch={batch} />
      </MemoryRouter>,
    );
    expect(screen.getAllByText("CI Split (Bisecting)").length).toBe(2);
    expect(screen.getByText("Isolated Culprit")).toBeInTheDocument();
    expect(screen.getAllByText("Fast-Forward Clean").length).toBe(2);

    // 32 failing tickets hit depth >= 4 with 2 PRs per leaf — must NOT label multi-PR nodes as Isolated Culprit
    const largeTickets = Array.from({ length: 32 }, (_, idx) => ({
      ticket_id: idx + 1,
      title: `PR ${idx + 1}`,
      state: "failed",
      dlt_id: null,
      pr_number: idx + 1,
      missed_conflict: true,
    }));
    rerender(
      <MemoryRouter>
        <WaveBisectTree batch={{ ...batch, ticket_ids: largeTickets.map((t) => t.ticket_id), tickets: largeTickets }} />
      </MemoryRouter>,
    );
    expect(screen.queryByText("Isolated Culprit")).not.toBeInTheDocument();
    expect(screen.getAllByText("Bisect Depth Limit (2 PRs)").length).toBe(16);
  });

  it("ConfirmActionButton requires explicit AlertDialog confirmation before running action", async () => {
    const user = userEvent.setup();
    const onConfirm = vi.fn();
    render(
      <ConfirmActionButton
        triggerLabel="Cancel Ticket"
        dialogTitle="Cancel ticket #42?"
        dialogDescription="Releases active locks."
        confirmLabel="Confirm Cancel"
        onConfirm={onConfirm}
      />,
    );

    await user.click(screen.getByRole("button", { name: "Cancel Ticket" }));
    const dialog = screen.getByRole("alertdialog");
    expect(within(dialog).getByText("Cancel ticket #42?")).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(onConfirm).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: "Cancel Ticket" }));
    await user.click(screen.getByRole("button", { name: "Confirm Cancel" }));
    expect(onConfirm).toHaveBeenCalledTimes(1);
  });

  it("SubmitTicketDrawer handles labeled inputs, blast-radius preview, Escape, and dirty-draft confirmation", async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          blast_radius: { dependents: ["CMP-A"] },
          lock_collisions: [
            {
              repo_id: 1,
              ticket_id: 9,
              ticket_state: "building",
              dlt_id: "DLT-9",
              scope_kind: "entity_direct",
              scope_key: "CMP-A",
              operation: "modify",
              lock_state: "held",
            },
          ],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );

    const Stub = createRoutesStub([
      {
        path: "/",
        Component: () => (
          <SubmitTicketDrawer
            onClose={onClose}
            repos={[{ id: 1, slug: "mchawa/eidos-factory", forge: "github", default_branch: "main", indexed_main_sha: null, created_at: "2026-12-26T00:00:00Z" }]}
            config={null}
          />
        ),
      },
      {
        path: "/tickets",
        action: async () => ({ ok: true, ticket_id: 50, workflow_id: "wf-50" }),
      },
    ]);

    try {
      render(<Stub initialEntries={["/"]} />);
      expect(screen.getByRole("dialog", { name: /Dispatch New Ticket/i })).toBeInTheDocument();

      // Empty preview shows actionable error
      await user.click(screen.getByRole("button", { name: "Preview Impact" }));
      expect(screen.getByText(/Enter a file path or Eidos ID/i)).toBeInTheDocument();

      // Successful preview surfaces collision alert
      await user.type(screen.getByLabelText(/Blast-radius target/i), "CMP-A");
      await user.click(screen.getByRole("button", { name: "Preview Impact" }));
      expect(await screen.findByText(/1 active lock collision/i)).toBeInTheDocument();

      // Closing dirty form prompts discard confirmation
      await user.type(screen.getByLabelText("Ticket Title"), "Add validation");
      await user.keyboard("{Escape}");
      expect(screen.getByRole("alertdialog", { name: /Discard unsaved ticket draft/i })).toBeInTheDocument();
      expect(onClose).not.toHaveBeenCalled();

      await user.click(screen.getByRole("button", { name: "Discard Draft" }));
      expect(onClose).toHaveBeenCalledTimes(1);
    } finally {
      fetchSpy.mockRestore();
    }
  });
});
