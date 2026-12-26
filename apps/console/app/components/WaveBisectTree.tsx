import { Link } from "react-router";
import type { WaveBatchItem, WaveMemberTicket } from "~/lib/types";
import { StatusBadge } from "./StatusBadge";

interface BisectNode {
  label: string;
  members: WaveMemberTicket[];
  status: "clean" | "bisect" | "culprit";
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
  if (members.length <= 1 || depth >= 4) {
    return { label: prefix, members, status: "culprit" };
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
  const tone = node.status === "clean" ? "merged" : node.status === "culprit" ? "failed" : "bisecting";
  const labelText =
    node.status === "clean"
      ? "Fast-Forward Clean"
      : node.status === "culprit"
        ? "Isolated Culprit"
        : "CI Split (Bisecting)";

  return (
    <div style={{ display: "grid", gap: "8px" }}>
      <div
        style={{
          padding: "10px 12px",
          borderRadius: "var(--radius-sm)",
          border: `1px solid ${
            node.status === "culprit"
              ? "var(--tone-danger)"
              : node.status === "clean"
                ? "var(--tone-success)"
                : "var(--tone-warning)"
          }`,
          background: "var(--bg-surface)",
          display: "flex",
          flexDirection: "column",
          gap: "6px",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: "8px", flexWrap: "wrap" }}>
          <span className="mono" style={{ fontSize: "12px", fontWeight: 600 }}>
            {node.label} ({node.members.length} PR{node.members.length === 1 ? "" : "s"})
          </span>
          <StatusBadge value={tone} label={labelText} />
        </div>
        <div style={{ display: "flex", gap: "5px", flexWrap: "wrap" }}>
          {node.members.map((m) => (
            <Link
              key={m.ticket_id}
              to={`/tickets/${m.ticket_id}`}
              className={`badge ${isSuspect(m) ? "badge-danger" : "badge-neutral"}`}
              title={`${m.title} (${m.state})`}
            >
              #{m.ticket_id} {m.dlt_id ? `· ${m.dlt_id}` : ""}
            </Link>
          ))}
        </div>
      </div>

      {(node.left || node.right) && (
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))",
            gap: "10px",
            paddingLeft: "14px",
            borderLeft: "2px solid var(--border-strong)",
          }}
        >
          {node.left && <BisectBranch node={node.left} />}
          {node.right && <BisectBranch node={node.right} />}
        </div>
      )}
    </div>
  );
}

export function WaveBisectTree({ batch }: { batch: WaveBatchItem }) {
  if (batch.tickets.length === 0) {
    return <div className="empty-state">No member tickets in this wave batch.</div>;
  }
  const root = buildBisectTree(batch.tickets, batch.wave_branch);
  return (
    <div className="viz-canvas" aria-label={`Binary bisection tree for ${batch.wave_branch}`}>
      <BisectBranch node={root} />
    </div>
  );
}
