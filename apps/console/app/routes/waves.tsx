import { CheckCircle2, ChevronLeft, ChevronRight, GitMerge, Play } from "lucide-react";
import {
  Form,
  Link,
  useActionData,
  useNavigation,
  useOutletContext,
  useSearchParams,
} from "react-router";

import type { ConsoleOutletContext } from "./console-layout";
import type { Route } from "./+types/waves";
import { StatusBadge } from "~/components/StatusBadge";
import { WaveBisectTree } from "~/components/WaveBisectTree";
import { Alert, AlertDescription } from "~/components/ui/alert";
import { Badge } from "~/components/ui/badge";
import { Button } from "~/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader } from "~/components/ui/card";
import { Empty, EmptyDescription, EmptyTitle } from "~/components/ui/empty";
import { NativeSelect } from "~/components/ui/native-select";
import { ConsoleApiError, createConsoleApiClient } from "~/lib/api.server";
import { formatRelativeAge } from "~/lib/format";
import { requireOperatorSession } from "~/lib/session.server";
import { parseIntStrict } from "~/lib/validation";

const WAVE_STATES = ["assembling", "testing", "bisecting", "merged", "aborted"] as const;
const PAGE_SIZE = 10;

export const meta: Route.MetaFunction = () => [
  { title: "Wave Merge Queue — Eidos Factory Console" },
  {
    name: "description",
    content: "Monitor batched wave merges and binary bisection culprit isolation.",
  },
];

export async function loader({ request }: Route.LoaderArgs) {
  const session = await requireOperatorSession(request);
  const url = new URL(request.url);
  const state = url.searchParams.get("state") || "";
  const page = parseIntStrict(url.searchParams.get("page"), { min: 1, defaultValue: 1 }) ?? 1;
  const client = createConsoleApiClient({ actor: session.actor });
  const waves = await client.listWaves({ state: state || undefined, limit: 100 });
  const totalPages = Math.max(1, Math.ceil(waves.items.length / PAGE_SIZE));
  const safePage = Math.min(page, totalPages);
  const offset = (safePage - 1) * PAGE_SIZE;
  return {
    waves: waves.items.slice(offset, offset + PAGE_SIZE),
    total: waves.total,
    page: safePage,
    totalPages,
    stateFilter: state,
    serverNowMs: Date.now(),
  };
}

export async function action({ request }: Route.ActionArgs) {
  const session = await requireOperatorSession(request);
  const formData = await request.formData();
  const intent = String(formData.get("intent") || "");
  if (intent !== "run_wave") {
    return Response.json({ ok: false, error: "Unsupported wave action." }, { status: 400 });
  }
  const repoId = parseIntStrict(formData.get("repo_id"), {
    min: 1,
    max: 1_000_000,
    defaultValue: 1,
  });
  if (repoId === null) {
    return Response.json(
      { ok: false, error: "repo_id must be a positive integer." },
      { status: 400 },
    );
  }
  const client = createConsoleApiClient({ actor: session.actor });
  try {
    const receipt = await client.triggerWaveMerge({ repo_id: repoId });
    return {
      ok: true,
      message: `Triggered WaveMergeWorkflow (${receipt.workflow_id}) for ${receipt.repo_slug} (max batch ${receipt.max_batch_size}).`,
    };
  } catch (err) {
    const status = err instanceof ConsoleApiError ? err.status : 500;
    const msg = err instanceof Error ? err.message : "Failed to trigger wave merge.";
    return Response.json({ ok: false, error: msg }, { status });
  }
}

export default function WaveQueuePage({ loaderData }: Route.ComponentProps) {
  const { waves, total, page, totalPages, stateFilter, serverNowMs } = loaderData;
  const { overview } = useOutletContext<ConsoleOutletContext>();
  const actionData = useActionData<{ ok?: boolean; message?: string; error?: string }>();
  const navigation = useNavigation();
  const runningWave = navigation.state === "submitting";
  const [, setSearchParams] = useSearchParams();
  const repos = overview?.repos ?? [];
  const breakerOpen = overview?.circuit_breaker.state === "open";

  const setFilter = (nextState: string) => {
    setSearchParams((prev) => {
      const next = new URLSearchParams(prev);
      if (nextState) next.set("state", nextState);
      else next.delete("state");
      next.delete("page");
      return next;
    });
  };

  const setPage = (nextPage: number) => {
    setSearchParams((prev) => {
      const next = new URLSearchParams(prev);
      if (nextPage <= 1) next.delete("page");
      else next.set("page", String(nextPage));
      return next;
    });
  };

  return (
    <>
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="m-0 text-[21px] font-semibold tracking-[-0.02em] text-foreground">
            Wave Merge Queue &amp; Bisection
          </h1>
          <p className="m-0 mt-1 text-[13px] text-ink-secondary">
            Batched disjoint PR merges via <code className="mono">WaveMergeWorkflow</code> &amp;{" "}
            <code className="mono">WaveBisectCoordinator</code> — green batches fast-forward{" "}
            <code className="mono">main</code>; failing batches bisect without dropping healthy PRs.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Form method="post" className="inline-flex flex-wrap items-center gap-1.5">
            <input type="hidden" name="intent" value="run_wave" />
            {repos.length > 1 ? (
              <NativeSelect
                aria-label="Target repository for wave merge"
                name="repo_id"
                className="h-7 w-auto min-w-[130px] text-xs"
                defaultValue={String(repos[0]?.id ?? 1)}
              >
                {repos.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.slug}
                  </option>
                ))}
              </NativeSelect>
            ) : (
              <input type="hidden" name="repo_id" value={String(repos[0]?.id ?? 1)} />
            )}
            <Button
              id="trigger-wave-merge-btn"
              type="submit"
              variant="default"
              size="sm"
              disabled={runningWave || breakerOpen}
              title={
                breakerOpen
                  ? "Dispatch is paused while the circuit breaker is open"
                  : "Start WaveMergeWorkflow for disjoint ready PRs"
              }
            >
              <Play data-icon="inline-start" />
              {runningWave ? "Triggering Wave…" : "Trigger Wave Merge"}
            </Button>
          </Form>

          <Button
            type="button"
            variant={stateFilter === "" ? "default" : "outline"}
            size="sm"
            aria-pressed={stateFilter === ""}
            onClick={() => setFilter("")}
          >
            {stateFilter === "" ? `All (${total})` : "All"}
          </Button>
          {WAVE_STATES.map((st) => (
            <Button
              key={st}
              type="button"
              variant={stateFilter === st ? "default" : "outline"}
              size="sm"
              aria-pressed={stateFilter === st}
              onClick={() => setFilter(st)}
            >
              {st}
            </Button>
          ))}
        </div>
      </div>

      {actionData?.message && (
        <Alert variant="success" role="status" id="waves-feedback">
          <CheckCircle2 />
          <AlertDescription>{actionData.message}</AlertDescription>
        </Alert>
      )}
      {actionData?.error && (
        <Alert variant="danger" role="alert" id="waves-error">
          <AlertDescription>{actionData.error}</AlertDescription>
        </Alert>
      )}

      {waves.length === 0 ? (
        <Card>
          <Empty>
            <GitMerge aria-hidden="true" />
            <EmptyTitle>No Wave Batches Recorded</EmptyTitle>
            <EmptyDescription>
              Batched merge waves appear here as disjoint verified PRs enter the merge queue.
            </EmptyDescription>
          </Empty>
        </Card>
      ) : (
        <div className="flex flex-col gap-3.5">
          {waves.map((batch) => (
            <Card key={batch.id} id={`wave-card-${batch.id}`}>
              <CardHeader>
                <div className="flex flex-wrap items-center gap-2.5">
                  <GitMerge className="size-4 text-ink-secondary" aria-hidden="true" />
                  <span className="mono font-bold text-foreground">{batch.wave_branch}</span>
                  <StatusBadge value={batch.state} />
                  <Badge variant="neutral">{batch.repo_slug}</Badge>
                  <Badge variant="neutral">{batch.ticket_ids.length} ticket(s)</Badge>
                </div>
                <CardDescription>
                  created {formatRelativeAge(batch.created_at, serverNowMs)}
                  {batch.merged_at
                    ? ` · merged ${formatRelativeAge(batch.merged_at, serverNowMs)}`
                    : ""}
                </CardDescription>
              </CardHeader>

              <CardContent className="flex flex-col gap-3">
                <div className="flex flex-wrap gap-1.5">
                  {batch.tickets.map((t) => (
                    <Button key={t.ticket_id} asChild variant="outline" size="sm" className="gap-1.5 px-2">
                      <Link to={`/tickets/${t.ticket_id}`}>
                        <span className="mono">#{t.ticket_id}</span>
                        <span>{t.title.length > 34 ? `${t.title.slice(0, 33)}…` : t.title}</span>
                        <StatusBadge value={t.state} />
                      </Link>
                    </Button>
                  ))}
                </div>

                {(batch.state === "bisecting" ||
                  batch.state === "aborted" ||
                  batch.tickets.some((t) => t.state === "failed" || t.missed_conflict)) && (
                  <div className="flex flex-col gap-1.5">
                    <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
                      Binary Bisection Isolation Plan
                    </span>
                    <WaveBisectTree batch={batch} />
                  </div>
                )}
              </CardContent>
            </Card>
          ))}

          {totalPages > 1 && (
            <nav
              aria-label="Wave batch pagination"
              className="flex items-center justify-between gap-3 pt-1 text-xs text-ink-secondary"
            >
              <span className="mono">
                Page {page} of {totalPages}
              </span>
              <div className="flex items-center gap-2">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={page <= 1}
                  onClick={() => setPage(page - 1)}
                >
                  <ChevronLeft data-icon="inline-start" />
                  Previous
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={page >= totalPages}
                  onClick={() => setPage(page + 1)}
                >
                  Next
                  <ChevronRight data-icon="inline-end" />
                </Button>
              </div>
            </nav>
          )}
        </div>
      )}
    </>
  );
}
