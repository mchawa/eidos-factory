import { AlertTriangle, Crosshair } from "lucide-react";
import { useState } from "react";

import { StatusBadge } from "~/components/StatusBadge";
import { Alert, AlertDescription } from "~/components/ui/alert";
import { Button } from "~/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "~/components/ui/card";
import { Field, FieldLabel } from "~/components/ui/field";
import { Input } from "~/components/ui/input";
import type { BlastRadiusPreviewPayload } from "~/lib/types";

export function BlastRadiusPreview({
  repoId,
  fallbackTarget,
}: {
  repoId: string;
  fallbackTarget: string;
}) {
  const [previewTarget, setPreviewTarget] = useState("");
  const [state, setState] = useState<{
    loading: boolean;
    error: string | null;
    data: BlastRadiusPreviewPayload | null;
  }>({ loading: false, error: null, data: null });

  const runPreview = async () => {
    const candidate = previewTarget.trim() || fallbackTarget.trim();
    if (!candidate) {
      setState({
        loading: false,
        error: "Enter a file path or Eidos ID (e.g. CMP-DB-REPOSITORY).",
        data: null,
      });
      return;
    }
    setState({ loading: true, error: null, data: null });
    try {
      const resp = await fetch("/api/blast-radius", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          target: candidate,
          depth: 2,
          repo_id: Number(repoId) || 1,
        }),
      });
      const json = (await resp.json()) as BlastRadiusPreviewPayload & { error?: string };
      if (!resp.ok) {
        setState({
          loading: false,
          error: json.error || `Preview failed (${resp.status}).`,
          data: null,
        });
        return;
      }
      setState({ loading: false, error: null, data: json });
    } catch {
      setState({
        loading: false,
        error: "Network error contacting blast-radius preview.",
        data: null,
      });
    }
  };

  return (
    <Card className="bg-secondary shadow-none">
      <CardHeader className="px-3 py-2">
        <CardTitle className="text-[12.5px]">
          <Crosshair />
          Blast-Radius &amp; Lock Collision Preview
        </CardTitle>
        <Button
          id="run-blast-preview"
          type="button"
          size="sm"
          onClick={runPreview}
          disabled={state.loading}
        >
          {state.loading ? "Analyzing…" : "Preview Impact"}
        </Button>
      </CardHeader>
      <CardContent className="flex flex-col gap-2 px-3 py-2.5">
        <Field>
          <FieldLabel htmlFor="blast-preview-target" className="sr-only">
            Blast-radius target entity ID or file path
          </FieldLabel>
          <Input
            id="blast-preview-target"
            type="text"
            className="font-mono text-xs"
            placeholder="CMP-DB-REPOSITORY or repo-relative path…"
            spellCheck={false}
            autoComplete="off"
            value={previewTarget}
            onChange={(e) => setPreviewTarget(e.target.value)}
          />
        </Field>
        {state.error && (
          <Alert variant="warning" role="alert" className="px-2.5 py-1.5 text-xs">
            <AlertDescription className="text-xs">{state.error}</AlertDescription>
          </Alert>
        )}
        {state.data && (
          <div className="flex flex-col gap-2" aria-live="polite">
            {state.data.lock_collisions.length > 0 ? (
              <Alert variant="warning" className="justify-start px-2.5 py-2 text-xs">
                <AlertTriangle />
                <AlertDescription className="text-xs">
                  <strong>{state.data.lock_collisions.length} active lock collision(s)</strong>{" "}
                  detected — ticket will queue in <code className="mono">waiting_lock</code>.
                </AlertDescription>
              </Alert>
            ) : (
              <Alert variant="success" className="px-2.5 py-2 text-xs">
                <AlertDescription className="text-xs">
                  Zero active lock collisions detected for this target.
                </AlertDescription>
              </Alert>
            )}
            {state.data.lock_collisions.length > 0 && (
              <div className="flex flex-wrap gap-1.5">
                {state.data.lock_collisions.map((c, idx) => (
                  <StatusBadge
                    key={`${c.ticket_id}-${c.scope_key}-${idx}`}
                    value={c.lock_state === "held" ? "blocked" : "waiting_lock"}
                    label={`#${c.ticket_id} · ${c.scope_key} (${c.lock_state})`}
                  />
                ))}
              </div>
            )}
            <pre className="m-0 max-h-[150px] overflow-auto rounded-sm border border-border bg-card p-2.5 font-mono text-xs break-words whitespace-pre-wrap">
              {JSON.stringify(state.data.blast_radius, null, 2)}
            </pre>
          </div>
        )}
      </CardContent>
    </Card>
  );
}
