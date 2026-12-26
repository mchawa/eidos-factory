import { useEffect, useState } from "react";
import { useFetcher } from "react-router";
import { AlertTriangle, Crosshair, Plus, X } from "lucide-react";

import type { BlastRadiusPreviewPayload, RepoSummary, SanitizedConfigPayload } from "~/lib/types";
import { StatusBadge } from "./StatusBadge";

const DEFAULT_MODELS: Record<string, string> = {
  anthropic: "claude-sonnet-4-6",
  openai: "gpt-5",
  google: "gemini-2.5-pro",
};

export function SubmitTicketDrawer({
  open,
  onClose,
  repos,
  config,
}: {
  open: boolean;
  onClose: () => void;
  repos: RepoSummary[];
  config: SanitizedConfigPayload | null;
}) {
  const submitFetcher = useFetcher<{ ok?: boolean; error?: string; workflow_id?: string; ticket_id?: number }>();
  const providers = config ? Object.keys(config.x_eidos.providers) : ["anthropic", "openai", "google"];
  const [provider, setProvider] = useState(providers[0] || "anthropic");
  const [model, setModel] = useState(DEFAULT_MODELS[providers[0] || "anthropic"] || "claude-sonnet-4-6");
  const [repoId, setRepoId] = useState(String(repos[0]?.id ?? 1));
  const [filePathsText, setFilePathsText] = useState("");
  const [previewTarget, setPreviewTarget] = useState("");
  const [previewState, setPreviewState] = useState<{
    loading: boolean;
    error: string | null;
    data: BlastRadiusPreviewPayload | null;
  }>({ loading: false, error: null, data: null });

  useEffect(() => {
    if (submitFetcher.state === "idle" && submitFetcher.data?.ok) {
      onClose();
    }
  }, [submitFetcher.state, submitFetcher.data, onClose]);

  if (!open) return null;

  const handleProviderChange = (next: string) => {
    setProvider(next);
    if (DEFAULT_MODELS[next]) {
      setModel(DEFAULT_MODELS[next]);
    }
  };

  const runBlastRadiusPreview = async () => {
    const candidate =
      previewTarget.trim() ||
      filePathsText
        .split(/\r?\n|,/)
        .map((s) => s.trim())
        .find(Boolean) ||
      "";
    if (!candidate) {
      setPreviewState({ loading: false, error: "Enter a file path or Eidos ID (e.g. CMP-DB-REPOSITORY).", data: null });
      return;
    }
    setPreviewState({ loading: true, error: null, data: null });
    try {
      const resp = await fetch("/api/blast-radius", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ target: candidate, depth: 2, repo_id: Number(repoId) || 1 }),
      });
      const json = (await resp.json()) as BlastRadiusPreviewPayload & { error?: string };
      if (!resp.ok) {
        setPreviewState({ loading: false, error: json.error || `Preview failed (${resp.status})`, data: null });
        return;
      }
      setPreviewState({ loading: false, error: null, data: json });
    } catch {
      setPreviewState({ loading: false, error: "Network error contacting blast-radius preview.", data: null });
    }
  };

  const busy = submitFetcher.state !== "idle";

  return (
    <div className="drawer-backdrop" role="dialog" aria-modal="true" aria-labelledby="submit-drawer-title">
      <div className="drawer-panel">
        <div className="drawer-header">
          <div>
            <h2 id="submit-drawer-title" className="panel-title">
              <Plus size={16} />
              Dispatch New Ticket
            </h2>
            <span className="panel-meta">POST /v1/tickets → SinglePRTicketWorkflow</span>
          </div>
          <button
            id="close-submit-drawer"
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={onClose}
            aria-label="Close submit drawer"
          >
            <X size={16} />
          </button>
        </div>

        <div className="drawer-body">
          {submitFetcher.data?.error && (
            <div className="banner banner-danger" role="alert">
              <span>{submitFetcher.data.error}</span>
            </div>
          )}

          <submitFetcher.Form method="post" action="/tickets" className="form-grid" id="submit-ticket-form">
            <input type="hidden" name="intent" value="create_ticket" />

            <div className="two-col-even">
              <div className="field">
                <label htmlFor="ticket-repo-id">Repository</label>
                <select
                  id="ticket-repo-id"
                  name="repo_id"
                  className="select"
                  value={repoId}
                  onChange={(e) => setRepoId(e.target.value)}
                >
                  {repos.length > 0 ? (
                    repos.map((r) => (
                      <option key={r.id} value={r.id}>
                        {r.slug} ({r.forge})
                      </option>
                    ))
                  ) : (
                    <option value="1">Primary repository (#1)</option>
                  )}
                </select>
              </div>
              <div className="field">
                <label htmlFor="ticket-mode">Workflow Track</label>
                <select id="ticket-mode" name="mode" className="select" defaultValue="planned">
                  <option value="planned">planned (Draft DLT-* PR → Approval → Build)</option>
                  <option value="direct">direct (Localized fix, skip Draft DLT-*)</option>
                  <option value="exploration">exploration (Isolated EXP-* spike)</option>
                </select>
              </div>
            </div>

            <div className="field">
              <label htmlFor="ticket-title">Ticket Title</label>
              <input
                id="ticket-title"
                name="title"
                type="text"
                className="input"
                placeholder="e.g. Add idempotency key validation to intake webhook handler"
                maxLength={300}
                required
              />
            </div>

            <div className="field">
              <label htmlFor="ticket-body">Specification / Task Brief</label>
              <textarea
                id="ticket-body"
                name="body"
                className="textarea"
                placeholder="Acceptance criteria, target capabilities, invariants, or issue context..."
              />
            </div>

            <div className="two-col-even">
              <div className="field">
                <label htmlFor="ticket-provider">Model Provider Queue</label>
                <select
                  id="ticket-provider"
                  name="provider"
                  className="select"
                  value={provider}
                  onChange={(e) => handleProviderChange(e.target.value)}
                >
                  {providers.map((p) => (
                    <option key={p} value={p}>
                      {p} (cap {config?.x_eidos.providers[p]?.max_concurrent_runs ?? "—"})
                    </option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label htmlFor="ticket-model">Model Identifier</label>
                <input
                  id="ticket-model"
                  name="model"
                  type="text"
                  className="input input-mono"
                  value={model}
                  onChange={(e) => setModel(e.target.value)}
                  required
                />
              </div>
            </div>

            <div className="two-col-even">
              <div className="field">
                <label htmlFor="ticket-priority">Priority (lower = higher priority)</label>
                <input
                  id="ticket-priority"
                  name="priority"
                  type="number"
                  className="input input-mono"
                  defaultValue={50}
                  min={1}
                  max={1000}
                />
              </div>
              <div className="field">
                <label htmlFor="ticket-file-paths">Target File Paths (one per line)</label>
                <textarea
                  id="ticket-file-paths"
                  name="file_paths"
                  className="textarea input-mono"
                  style={{ minHeight: "62px" }}
                  placeholder="apps/intake/src/eidos_factory/intake/app.py"
                  value={filePathsText}
                  onChange={(e) => setFilePathsText(e.target.value)}
                />
              </div>
            </div>

            {/* Live Blast-Radius Preview */}
            <div className="panel" style={{ background: "var(--bg-surface-subtle)" }}>
              <div className="panel-header" style={{ padding: "9px 12px" }}>
                <span className="panel-title" style={{ fontSize: "12.5px" }}>
                  <Crosshair size={14} />
                  Blast-Radius & Lock Collision Preview
                </span>
                <button
                  id="run-blast-preview"
                  type="button"
                  className="btn btn-sm"
                  onClick={runBlastRadiusPreview}
                  disabled={previewState.loading}
                >
                  {previewState.loading ? "Analyzing..." : "Preview Impact"}
                </button>
              </div>
              <div className="panel-body" style={{ padding: "10px 12px", display: "grid", gap: "8px" }}>
                <input
                  id="blast-preview-target"
                  type="text"
                  className="input input-mono"
                  placeholder="Entity ID (CMP-DB-REPOSITORY) or repo-relative path..."
                  value={previewTarget}
                  onChange={(e) => setPreviewTarget(e.target.value)}
                />
                {previewState.error && (
                  <div style={{ fontSize: "12px", color: "var(--tone-warning)" }}>{previewState.error}</div>
                )}
                {previewState.data && (
                  <div style={{ display: "grid", gap: "8px" }}>
                    {previewState.data.lock_collisions.length > 0 ? (
                      <div className="banner banner-warning" style={{ padding: "8px 10px", justifyContent: "flex-start" }}>
                        <AlertTriangle size={15} style={{ flexShrink: 0 }} />
                        <span>
                          <strong>{previewState.data.lock_collisions.length} active lock collision(s)</strong> detected
                          within blast radius — this ticket will serialize in <code className="mono">waiting_lock</code>.
                        </span>
                      </div>
                    ) : (
                      <div className="banner banner-success" style={{ padding: "8px 10px" }}>
                        <span>Zero active delta_locks collisions detected for this target.</span>
                      </div>
                    )}
                    {previewState.data.lock_collisions.length > 0 && (
                      <div style={{ display: "flex", flexWrap: "wrap", gap: "6px" }}>
                        {previewState.data.lock_collisions.map((c, idx) => (
                          <StatusBadge
                            key={`${c.ticket_id}-${c.scope_key}-${idx}`}
                            value={c.lock_state === "held" ? "blocked" : "waiting_lock"}
                            label={`#${c.ticket_id} · ${c.scope_key} (${c.lock_state})`}
                          />
                        ))}
                      </div>
                    )}
                    <pre className="code-block" style={{ maxHeight: "150px" }}>
                      {JSON.stringify(previewState.data.blast_radius, null, 2)}
                    </pre>
                  </div>
                )}
              </div>
            </div>

            <div style={{ display: "flex", justifyContent: "flex-end", gap: "8px", paddingTop: "4px" }}>
              <button type="button" className="btn" onClick={onClose}>
                Cancel
              </button>
              <button id="submit-ticket-btn" type="submit" className="btn btn-primary" disabled={busy}>
                <Plus size={15} />
                {busy ? "Dispatching..." : "Dispatch Ticket"}
              </button>
            </div>
          </submitFetcher.Form>
        </div>
      </div>
    </div>
  );
}
