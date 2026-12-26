import { Link, useSearchParams } from "react-router";
import { GitMerge } from "lucide-react";

import type { Route } from "./+types/waves";
import { StatusBadge } from "~/components/StatusBadge";
import { WaveBisectTree } from "~/components/WaveBisectTree";
import { createConsoleApiClient } from "~/lib/api.server";
import { formatRelativeAge } from "~/lib/format";
import { requireOperatorSession } from "~/lib/session.server";

const WAVE_STATES = ["assembling", "testing", "bisecting", "merged", "aborted"] as const;

export const meta: Route.MetaFunction = () => [
  { title: "Wave Merge Queue — Eidos Factory Console" },
  { name: "description", content: "Monitor batched wave merges and binary bisection culprit isolation." },
];

export async function loader({ request }: Route.LoaderArgs) {
  const session = await requireOperatorSession(request);
  const url = new URL(request.url);
  const state = url.searchParams.get("state") || "";
  const client = createConsoleApiClient({ actor: session.actor });
  const waves = await client.listWaves({ state: state || undefined, limit: 50 });
  return { waves: waves.items, total: waves.total, stateFilter: state, serverNowMs: Date.now() };
}

export default function WaveQueuePage({ loaderData }: Route.ComponentProps) {
  const { waves, total, stateFilter, serverNowMs } = loaderData;
  const [, setSearchParams] = useSearchParams();

  const setFilter = (nextState: string) => {
    setSearchParams((prev) => {
      const next = new URLSearchParams(prev);
      if (nextState) next.set("state", nextState);
      else next.delete("state");
      return next;
    });
  };

  return (
    <>
      <div className="page-header">
        <div>
          <h1 className="page-title">Wave Merge Queue &amp; Bisection</h1>
          <p className="page-subtitle">
            Batched disjoint PR merges via <code className="mono">WaveBisectCoordinator</code> — green batches fast-forward{" "}
            <code className="mono">main</code>; failing batches bisect without dropping healthy PRs.
          </p>
        </div>
        <div className="header-actions">
          <button
            type="button"
            className={`btn btn-sm ${stateFilter === "" ? "btn-primary" : ""}`}
            onClick={() => setFilter("")}
          >
            All ({total})
          </button>
          {WAVE_STATES.map((st) => (
            <button
              key={st}
              type="button"
              className={`btn btn-sm ${stateFilter === st ? "btn-primary" : ""}`}
              onClick={() => setFilter(st)}
            >
              {st}
            </button>
          ))}
        </div>
      </div>

      {waves.length === 0 ? (
        <section className="panel">
          <div className="empty-state">
            <GitMerge size={28} />
            <strong>No Wave Batches Recorded</strong>
            <span>Batched merge waves appear here as disjoint verified PRs enter the merge queue.</span>
          </div>
        </section>
      ) : (
        <div style={{ display: "grid", gap: "14px" }}>
          {waves.map((batch) => (
            <article key={batch.id} className="panel" id={`wave-card-${batch.id}`}>
              <div className="panel-header">
                <div style={{ display: "flex", alignItems: "center", gap: "10px", flexWrap: "wrap" }}>
                  <GitMerge size={15} />
                  <span className="mono" style={{ fontWeight: 700 }}>
                    {batch.wave_branch}
                  </span>
                  <StatusBadge value={batch.state} />
                  <span className="badge badge-neutral">{batch.repo_slug}</span>
                  <span className="badge badge-neutral">{batch.ticket_ids.length} ticket(s)</span>
                </div>
                <span className="panel-meta">
                  created {formatRelativeAge(batch.created_at, serverNowMs)}
                  {batch.merged_at ? ` · merged ${formatRelativeAge(batch.merged_at, serverNowMs)}` : ""}
                </span>
              </div>

              <div className="panel-body" style={{ display: "grid", gap: "12px" }}>
                <div style={{ display: "flex", gap: "6px", flexWrap: "wrap" }}>
                  {batch.tickets.map((t) => (
                    <Link
                      key={t.ticket_id}
                      to={`/tickets/${t.ticket_id}`}
                      className="btn btn-sm"
                      style={{ padding: "4px 8px" }}
                    >
                      <span className="mono">#{t.ticket_id}</span>
                      <span>{t.title.length > 34 ? `${t.title.slice(0, 33)}…` : t.title}</span>
                      <StatusBadge value={t.state} />
                    </Link>
                  ))}
                </div>

                {(batch.state === "bisecting" ||
                  batch.state === "aborted" ||
                  batch.tickets.some((t) => t.state === "failed" || t.missed_conflict)) && (
                  <div>
                    <div className="kpi-label" style={{ marginBottom: "6px" }}>
                      Binary Bisection Isolation Plan
                    </div>
                    <WaveBisectTree batch={batch} />
                  </div>
                )}
              </div>
            </article>
          ))}
        </div>
      )}
    </>
  );
}
