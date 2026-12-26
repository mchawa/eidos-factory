import { Link } from "react-router";

import { StatusBadge } from "~/components/StatusBadge";
import { badgeVariants } from "~/components/ui/badge";
import { Empty, EmptyDescription } from "~/components/ui/empty";
import type { WaveBatchItem, WaveMemberTicket } from "~/lib/types";
import { cn } from "~/lib/utils";

interface BisectNode {
  label: string;
  members: WaveMemberTicket[];
  status: "clean" | "bisect" | "culprit" | "depth-limit";
  left?: BisectNode;
  right?: BisectNode;
}

function isSuspect(ticket: WaveMemberTicket): boolean {
  return ticket.state === "failed" || ticket.state === "blocked" || ticket.missed_conflict;
}

function buildBisectTree(members: WaveMemberTicket[], prefix: string, depth = 0): BisectNode {
  const hasSuspect = members.some(isSuspect);
  if (!hasSuspect) {
    return { label: prefix, members, status: "clean" };
  }
  if (members.length <= 1) {
    return { label: prefix, members, status: "culprit" };
  }
  if (depth >= 4) {
    return { label: prefix, members, status: "depth-limit" };
  }
  const mid = Math.floor(members.length / 2);
  return {
    label: prefix,
    members,
    status: "bisect",
    left: buildBisectTree(members.slice(0, mid), `${prefix}.L`, depth + 1),
    right: buildBisectTree(members.slice(mid), `${prefix}.R`, depth + 1),
  };
}

function BisectBranch({ node }: { node: BisectNode }) {
  const tone =
    node.status === "clean"
      ? "merged"
      : node.status === "culprit"
        ? "failed"
        : "bisecting";
  const labelText =
    node.status === "clean"
      ? "Fast-Forward Clean"
      : node.status === "culprit"
        ? "Isolated Culprit"
        : node.status === "depth-limit"
          ? `Bisect Depth Limit (${node.members.length} PRs)`
          : "CI Split (Bisecting)";

  return (
    <div className="flex flex-col gap-2">
      <div
        className={cn(
          "flex flex-col gap-1.5 rounded-sm border bg-card px-3 py-2.5",
          node.status === "culprit"
            ? "border-destructive"
            : node.status === "clean"
              ? "border-success"
              : "border-warning",
        )}
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="mono text-xs font-semibold">
            {node.label} ({node.members.length} PR{node.members.length === 1 ? "" : "s"})
          </span>
          <StatusBadge value={tone} label={labelText} />
        </div>
        <div className="flex flex-wrap gap-1.5">
          {node.members.map((m) => (
            <Link
              key={m.ticket_id}
              to={`/tickets/${m.ticket_id}`}
              className={cn(
                badgeVariants({ variant: isSuspect(m) ? "danger" : "neutral" }),
                "min-h-6 no-underline hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring",
              )}
              title={`${m.title} (${m.state})`}
            >
              #{m.ticket_id} {m.dlt_id ? `· ${m.dlt_id}` : ""}
            </Link>
          ))}
        </div>
      </div>

      {(node.left || node.right) && (
        <div className="grid grid-cols-[repeat(auto-fit,minmax(220px,1fr))] gap-2.5 border-l-2 border-input pl-3.5">
          {node.left && <BisectBranch node={node.left} />}
          {node.right && <BisectBranch node={node.right} />}
        </div>
      )}
    </div>
  );
}

export function WaveBisectTree({ batch }: { batch: WaveBatchItem }) {
  if (batch.tickets.length === 0) {
    return (
      <Empty>
        <EmptyDescription>No member tickets in this wave batch.</EmptyDescription>
      </Empty>
    );
  }
  const root = buildBisectTree(batch.tickets, batch.wave_branch);
  return (
    <div
      className="w-full overflow-x-auto overscroll-x-contain rounded-sm border border-border bg-secondary p-3"
      aria-label={`Binary bisection tree for ${batch.wave_branch}`}
    >
      <BisectBranch node={root} />
    </div>
  );
}
