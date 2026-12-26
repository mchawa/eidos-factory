import { History, RotateCcw } from "lucide-react";
import { useEffect, useState } from "react";
import { useFetcher } from "react-router";

import { ConfirmActionButton } from "~/components/ConfirmActionButton";
import { Alert, AlertDescription } from "~/components/ui/alert";
import { Badge } from "~/components/ui/badge";
import { Empty, EmptyDescription } from "~/components/ui/empty";
import {
  Sheet,
  SheetBody,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "~/components/ui/sheet";
import { Skeleton } from "~/components/ui/skeleton";
import { formatRelativeAge } from "~/lib/format";
import type { RevisionRecord } from "~/lib/types";

function computeSnapshotDiff(
  current: Record<string, unknown>,
  target: Record<string, unknown>,
): Array<{ key: string; currentVal: string; targetVal: string }> {
  const keys = Array.from(new Set([...Object.keys(current), ...Object.keys(target)])).sort();
  const diffs: Array<{ key: string; currentVal: string; targetVal: string }> = [];
  for (const key of keys) {
    const cStr = JSON.stringify(current[key] ?? null);
    const tStr = JSON.stringify(target[key] ?? null);
    if (cStr !== tStr) {
      diffs.push({ key, currentVal: cStr, targetVal: tStr });
    }
  }
  return diffs;
}

export function RevisionHistorySheet({
  kind,
  entityId,
  entityLabel,
  currentVersion,
  currentSnapshot,
  onClose,
  onRollbackSuccess,
}: {
  kind: "agent" | "mcp";
  entityId: number;
  entityLabel: string;
  currentVersion: number;
  currentSnapshot: Record<string, unknown>;
  onClose: () => void;
  onRollbackSuccess?: (message: string) => void;
}) {
  const [revisions, setRevisions] = useState<RevisionRecord[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const rollbackFetcher = useFetcher<{ ok?: boolean; message?: string; error?: string }>();

  useEffect(() => {
    const controller = new AbortController();
    setRevisions(null);
    setLoadError(null);
    fetch(`/api/revisions?kind=${kind}&id=${entityId}`, { signal: controller.signal })
      .then(async (res) => {
        const data = (await res.json()) as { items?: RevisionRecord[]; error?: string };
        if (!res.ok) {
          throw new Error(data.error || `HTTP ${res.status}`);
        }
        setRevisions(data.items ?? []);
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        setLoadError(err instanceof Error ? err.message : "Failed to load revisions.");
      });
    return () => controller.abort();
  }, [kind, entityId]);

  useEffect(() => {
    if (rollbackFetcher.state === "idle" && rollbackFetcher.data?.ok) {
      if (rollbackFetcher.data.message && onRollbackSuccess) {
        onRollbackSuccess(rollbackFetcher.data.message);
      }
      onClose();
    }
  }, [rollbackFetcher.state, rollbackFetcher.data, onClose, onRollbackSuccess]);

  const busy = rollbackFetcher.state !== "idle";

  return (
    <Sheet
      open
      onOpenChange={(nextOpen) => {
        if (!nextOpen) onClose();
      }}
    >
      <SheetContent side="right" closeLabel="Close revision history">
        <SheetHeader>
          <SheetTitle>
            <History className="size-4" aria-hidden="true" />
            Revision History — {entityLabel}
          </SheetTitle>
          <SheetDescription>
            Compare immutable snapshots against current version v{currentVersion} and roll back as a
            new audited revision.
          </SheetDescription>
        </SheetHeader>

        <SheetBody>
          {rollbackFetcher.data?.error && (
            <Alert variant="danger" role="alert">
              <AlertDescription>{rollbackFetcher.data.error}</AlertDescription>
            </Alert>
          )}
          {loadError && (
            <Alert variant="danger" role="alert">
              <AlertDescription>{loadError}</AlertDescription>
            </Alert>
          )}
          {!loadError && revisions === null && (
            <div className="flex flex-col gap-3">
              <Skeleton className="h-20 w-full" />
              <Skeleton className="h-20 w-full" />
            </div>
          )}
          {!loadError && revisions !== null && revisions.length === 0 && (
            <Empty>
              <EmptyDescription>No revisions recorded yet.</EmptyDescription>
            </Empty>
          )}
          {revisions !== null && revisions.length > 0 && (
            <div className="flex flex-col gap-3">
              {revisions.map((rev) => {
                const diffs = computeSnapshotDiff(currentSnapshot, rev.snapshot);
                const isCurrent = rev.version === currentVersion;
                return (
                  <div
                    key={rev.id}
                    className="flex flex-col gap-2 rounded-sm border border-border bg-secondary p-3"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <Badge variant={isCurrent ? "success" : "neutral"}>v{rev.version}</Badge>
                        <span className="text-[12.5px] font-medium text-foreground">
                          {rev.change_summary || "Updated"}
                        </span>
                      </div>
                      <span className="mono text-[11px] text-muted-foreground">
                        {rev.changed_by} · {formatRelativeAge(rev.created_at)}
                      </span>
                    </div>

                    {isCurrent ? (
                      <div className="text-xs text-muted-foreground">Current active snapshot.</div>
                    ) : diffs.length === 0 ? (
                      <div className="text-xs text-muted-foreground">
                        Identical fields to current snapshot.
                      </div>
                    ) : (
                      <div className="flex flex-col gap-1.5 rounded-sm border border-border bg-card p-2">
                        {diffs.map((d) => (
                          <div key={d.key} className="grid grid-cols-1 gap-0.5 text-[11.5px]">
                            <span className="mono font-semibold text-foreground">{d.key}</span>
                            <span className="mono break-all text-destructive">
                              − {d.currentVal.slice(0, 180)}
                            </span>
                            <span className="mono break-all text-success">
                              + {d.targetVal.slice(0, 180)}
                            </span>
                          </div>
                        ))}
                      </div>
                    )}

                    {!isCurrent && (
                      <div className="flex justify-end">
                        <ConfirmActionButton
                          triggerLabel={`Rollback to v${rev.version}`}
                          triggerIcon={<RotateCcw data-icon="inline-start" />}
                          variant="outline"
                          size="sm"
                          disabled={busy}
                          dialogTitle={`Roll back ${entityLabel} to v${rev.version}?`}
                          dialogDescription={`Creates a new version copying snapshot v${rev.version} (v${currentVersion} remains preserved in history).`}
                          confirmLabel="Confirm Rollback"
                          onConfirm={() => {
                            const fd = new FormData();
                            fd.set(
                              "intent",
                              kind === "agent" ? "rollback_agent" : "rollback_mcp",
                            );
                            fd.set("entity_id", String(entityId));
                            fd.set("target_version", String(rev.version));
                            rollbackFetcher.submit(fd, { method: "post", action: "/agents" });
                          }}
                        />
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </SheetBody>
      </SheetContent>
    </Sheet>
  );
}
