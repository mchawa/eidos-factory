import "@testing-library/jest-dom/vitest";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";
import { LockContentionSvg } from "../app/components/LockContentionSvg";
import { StatusBadge } from "../app/components/StatusBadge";
import { WaveBisectTree } from "../app/components/WaveBisectTree";
import type { LockGraphPayload, WaveBatchItem } from "../app/lib/types";

describe("Operator Console visualization components", () => {
  it("renders StatusBadge with humanized state text", () => {
    render(<StatusBadge value="awaiting_spec_approval" />);
    expect(screen.getByText("awaiting spec approval")).toBeInTheDocument();
  });

  it("renders LockContentionSvg with holding, contested scope, and waiting columns", () => {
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

    render(<LockContentionSvg graph={graph} />);
    expect(screen.getByText(/HOLDING \/ BLOCKERS \(1\)/)).toBeInTheDocument();
    expect(screen.getByText(/CMP-DB-REPOSITORY/)).toBeInTheDocument();
    expect(screen.getByText(/WAITING TICKETS \(1\)/)).toBeInTheDocument();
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

  it("renders WaveBisectTree isolating failing culprit PRs from clean PRs", () => {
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

    render(
      <MemoryRouter>
        <WaveBisectTree batch={batch} />
      </MemoryRouter>,
    );
    expect(screen.getAllByText("CI Split (Bisecting)").length).toBe(2);
    expect(screen.getByText("Isolated Culprit")).toBeInTheDocument();
    expect(screen.getAllByText("Fast-Forward Clean").length).toBe(2);
  });
});
