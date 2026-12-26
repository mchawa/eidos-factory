import type * as React from "react";
import { useState } from "react";

import type { LockGraphPayload } from "~/lib/types";

function scopeNodeKey(repoId: number | undefined, scopeKey: string): string {
  return `${repoId ?? 0}:${scopeKey}`;
}

function handleNodeKeyDown(event: React.KeyboardEvent<SVGGElement>, action: () => void) {
  if (event.key === "Enter" || event.key === " ") {
    event.preventDefault();
    action();
  }
}

export function LockContentionSvg({
  graph,
  onSelectTicket,
}: {
  graph: LockGraphPayload;
  onSelectTicket?: (ticketId: number) => void;
}) {
  const [selectedScope, setSelectedScope] = useState<string | null>(null);

  const holders = graph.nodes.filter(
    (n) => n.role === "blocker" || n.role === "holding" || n.role === "both",
  );
  const waiters = graph.nodes.filter((n) => n.role === "waiting" || n.role === "both");
  const scopes = graph.hot_entities.slice(0, 14);

  const maxRows = Math.max(holders.length, scopes.length, waiters.length, 1);
  const rowGap = 54;
  const height = Math.max(220, maxRows * rowGap + 68);
  const width = 940;

  const holderX = 20;
  const scopeX = 345;
  const waiterX = 685;
  const boxW = 235;
  const boxH = 38;

  const holderPos = new Map<number, { x: number; y: number }>();
  holders.forEach((node, idx) => {
    holderPos.set(node.ticket_id, { x: holderX, y: 48 + idx * rowGap });
  });

  const scopePos = new Map<string, { x: number; y: number }>();
  scopes.forEach((sc, idx) => {
    scopePos.set(scopeNodeKey(sc.repo_id, sc.scope_key), { x: scopeX, y: 48 + idx * rowGap });
  });

  const waiterPos = new Map<number, { x: number; y: number }>();
  waiters.forEach((node, idx) => {
    waiterPos.set(node.ticket_id, { x: waiterX, y: 48 + idx * rowGap });
  });

  const heldLocks = graph.locks.filter((l) => l.lock_state === "held");
  const waitingLocks = graph.locks.filter((l) => l.lock_state === "declared");

  return (
    <div
      className="w-full overflow-x-auto overscroll-x-contain rounded-sm border border-border bg-secondary p-3"
      aria-label="Interactive delta_locks contention dependency graph"
    >
      <svg
        viewBox={`0 0 ${width} ${height}`}
        className="block h-auto w-full min-w-[740px]"
        role="group"
        aria-label="Lock contention graph mapping held tickets, contested scopes, and waiting tickets"
      >
        <text
          x={holderX}
          y={24}
          fontSize="11"
          fontWeight="600"
          fill="var(--ink-muted)"
          fontFamily="var(--font-mono)"
        >
          HOLDING / BLOCKERS ({holders.length})
        </text>
        <text
          x={scopeX}
          y={24}
          fontSize="11"
          fontWeight="600"
          fill="var(--ink-muted)"
          fontFamily="var(--font-mono)"
        >
          CONTESTED SCOPES ({scopes.length})
        </text>
        <text
          x={waiterX}
          y={24}
          fontSize="11"
          fontWeight="600"
          fill="var(--ink-muted)"
          fontFamily="var(--font-mono)"
        >
          WAITING TICKETS ({waiters.length})
        </text>

        {heldLocks.map((lk, idx) => {
          const scopeId = scopeNodeKey(lk.repo_id, lk.scope_key);
          const from = holderPos.get(lk.ticket_id);
          const to = scopePos.get(scopeId) ?? scopePos.get(scopeNodeKey(0, lk.scope_key));
          if (!from || !to) return null;
          const active = !selectedScope || selectedScope === scopeId;
          const x1 = from.x + boxW;
          const y1 = from.y + boxH / 2;
          const x2 = to.x;
          const y2 = to.y + boxH / 2;
          const cx = (x1 + x2) / 2;
          return (
            <path
              key={`held-${lk.repo_id}-${lk.ticket_id}-${lk.scope_key}-${idx}`}
              d={`M ${x1} ${y1} C ${cx} ${y1}, ${cx} ${y2}, ${x2} ${y2}`}
              fill="none"
              stroke="var(--tone-info)"
              strokeWidth={active ? 2 : 1}
              opacity={active ? 0.85 : 0.2}
              aria-hidden="true"
            />
          );
        })}

        {waitingLocks.map((lk, idx) => {
          const scopeId = scopeNodeKey(lk.repo_id, lk.scope_key);
          const from = scopePos.get(scopeId) ?? scopePos.get(scopeNodeKey(0, lk.scope_key));
          const to = waiterPos.get(lk.ticket_id);
          if (!from || !to) return null;
          const active = !selectedScope || selectedScope === scopeId;
          const x1 = from.x + boxW;
          const y1 = from.y + boxH / 2;
          const x2 = to.x;
          const y2 = to.y + boxH / 2;
          const cx = (x1 + x2) / 2;
          return (
            <path
              key={`wait-${lk.repo_id}-${lk.ticket_id}-${lk.scope_key}-${idx}`}
              d={`M ${x1} ${y1} C ${cx} ${y1}, ${cx} ${y2}, ${x2} ${y2}`}
              fill="none"
              stroke="var(--tone-warning)"
              strokeWidth={active ? 2 : 1}
              strokeDasharray="5 3"
              opacity={active ? 0.9 : 0.2}
              aria-hidden="true"
            />
          );
        })}

        {holders.map((node) => {
          const pos = holderPos.get(node.ticket_id);
          if (!pos) return null;
          const isBlocker = node.role === "blocker" || node.role === "both";
          const activate = () => onSelectTicket?.(node.ticket_id);
          return (
            <g
              key={`h-${node.ticket_id}`}
              className="svg-node"
              role="button"
              tabIndex={0}
              aria-label={`Inspect holding ticket #${node.ticket_id}: ${node.title}`}
              onClick={activate}
              onKeyDown={(e) => handleNodeKeyDown(e, activate)}
            >
              <rect
                className="svg-node-box"
                x={pos.x}
                y={pos.y}
                width={boxW}
                height={boxH}
                rx={5}
                fill="var(--bg-surface)"
                stroke={isBlocker ? "var(--tone-danger)" : "var(--tone-info)"}
                strokeWidth={1.5}
              />
              <text
                x={pos.x + 10}
                y={pos.y + 15}
                fontSize="11.5"
                fontWeight="600"
                fontFamily="var(--font-mono)"
                fill="var(--ink-primary)"
              >
                #{node.ticket_id} {node.dlt_id ? `· ${node.dlt_id}` : ""}
              </text>
              <text x={pos.x + 10} y={pos.y + 30} fontSize="11" fill="var(--ink-secondary)">
                {node.title.length > 29 ? `${node.title.slice(0, 28)}…` : node.title}
              </text>
            </g>
          );
        })}

        {scopes.map((sc) => {
          const scopeId = scopeNodeKey(sc.repo_id, sc.scope_key);
          const pos = scopePos.get(scopeId);
          if (!pos) return null;
          const isSelected = selectedScope === scopeId;
          const isContested = sc.waiting_count > 0;
          const toggleScope = () => setSelectedScope(isSelected ? null : scopeId);
          return (
            <g
              key={`s-${scopeId}`}
              className="svg-node"
              role="button"
              tabIndex={0}
              aria-pressed={isSelected}
              aria-label={`Highlight scope ${sc.scope_key}: ${sc.held_count} held, ${sc.waiting_count} waiting`}
              onClick={toggleScope}
              onKeyDown={(e) => handleNodeKeyDown(e, toggleScope)}
            >
              <rect
                className="svg-node-box"
                x={pos.x}
                y={pos.y}
                width={boxW}
                height={boxH}
                rx={5}
                fill={isSelected ? "var(--accent-tint)" : "var(--bg-surface)"}
                stroke={
                  isSelected
                    ? "var(--accent)"
                    : isContested
                      ? "var(--tone-warning)"
                      : "var(--border-strong)"
                }
                strokeWidth={isSelected ? 2 : 1.25}
              />
              <text
                x={pos.x + 10}
                y={pos.y + 15}
                fontSize="11.5"
                fontWeight="600"
                fontFamily="var(--font-mono)"
                fill="var(--ink-primary)"
              >
                {sc.scope_key.length > 28 ? `…${sc.scope_key.slice(-27)}` : sc.scope_key}
              </text>
              <text
                x={pos.x + 10}
                y={pos.y + 30}
                fontSize="10.5"
                fontFamily="var(--font-mono)"
                fill="var(--ink-muted)"
              >
                {sc.held_count} held · {sc.waiting_count} waiting · {sc.scope_kind}
              </text>
            </g>
          );
        })}

        {waiters.map((node) => {
          const pos = waiterPos.get(node.ticket_id);
          if (!pos) return null;
          const activate = () => onSelectTicket?.(node.ticket_id);
          return (
            <g
              key={`w-${node.ticket_id}`}
              className="svg-node"
              role="button"
              tabIndex={0}
              aria-label={`Inspect waiting ticket #${node.ticket_id}: ${node.title}`}
              onClick={activate}
              onKeyDown={(e) => handleNodeKeyDown(e, activate)}
            >
              <rect
                className="svg-node-box"
                x={pos.x}
                y={pos.y}
                width={boxW}
                height={boxH}
                rx={5}
                fill="var(--bg-surface)"
                stroke="var(--tone-warning)"
                strokeWidth={1.5}
              />
              <text
                x={pos.x + 10}
                y={pos.y + 15}
                fontSize="11.5"
                fontWeight="600"
                fontFamily="var(--font-mono)"
                fill="var(--ink-primary)"
              >
                #{node.ticket_id} {node.dlt_id ? `· ${node.dlt_id}` : ""}
              </text>
              <text x={pos.x + 10} y={pos.y + 30} fontSize="11" fill="var(--ink-secondary)">
                {node.title.length > 29 ? `${node.title.slice(0, 28)}…` : node.title}
              </text>
            </g>
          );
        })}
      </svg>
    </div>
  );
}
