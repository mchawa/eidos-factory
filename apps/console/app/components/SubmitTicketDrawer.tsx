import { Plus } from "lucide-react";
import { useEffect, useState } from "react";
import { useFetcher } from "react-router";

import { BlastRadiusPreview } from "~/components/BlastRadiusPreview";
import { Alert, AlertDescription } from "~/components/ui/alert";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "~/components/ui/alert-dialog";
import { Button } from "~/components/ui/button";
import { Field, FieldDescription, FieldGroup, FieldLabel } from "~/components/ui/field";
import { Input } from "~/components/ui/input";
import { NativeSelect } from "~/components/ui/native-select";
import {
  Sheet,
  SheetBody,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "~/components/ui/sheet";
import { Textarea } from "~/components/ui/textarea";
import {
  STAGE_TO_AGENT_ROLE,
  type AgentProfileRecord,
  type AllocationStage,
  type RepoSummary,
  type SanitizedConfigPayload,
} from "~/lib/types";

const DEFAULT_MODELS: Record<string, string> = {
  anthropic: "claude-sonnet-4-6",
  openai: "gpt-5",
  google: "gemini-2.5-pro",
};

const OVERRIDE_STAGES: readonly AllocationStage[] = [
  "triage",
  "research",
  "plan",
  "build",
  "review",
];

export function SubmitTicketDrawer({
  onClose,
  repos,
  config,
  agents = [],
}: {
  onClose: () => void;
  repos: RepoSummary[];
  config: SanitizedConfigPayload | null;
  agents?: AgentProfileRecord[];
}) {
  const submitFetcher = useFetcher<{
    ok?: boolean;
    error?: string;
    workflow_id?: string;
    ticket_id?: number;
  }>();
  const providers = config
    ? Object.keys(config.x_eidos.providers)
    : ["anthropic", "openai", "google"];
  const [providerMode, setProviderMode] = useState<"auto" | "manual">("auto");
  const [provider, setProvider] = useState(providers[0] || "");
  const [model, setModel] = useState(
    providers[0] ? DEFAULT_MODELS[providers[0]] || "" : "",
  );
  const [repoId, setRepoId] = useState(String(repos[0]?.id ?? 1));
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [domainTag, setDomainTag] = useState("");
  const [labelsText, setLabelsText] = useState("");
  const [filePathsText, setFilePathsText] = useState("");
  const [confirmDiscardOpen, setConfirmDiscardOpen] = useState(false);

  const isDirty = Boolean(
    title.trim() ||
      body.trim() ||
      filePathsText.trim() ||
      domainTag.trim() ||
      labelsText.trim() ||
      providerMode === "manual",
  );

  useEffect(() => {
    if (submitFetcher.state === "idle" && submitFetcher.data?.ok) {
      onClose();
    }
  }, [submitFetcher.state, submitFetcher.data, onClose]);

  useEffect(() => {
    if (!isDirty) return;
    const handleBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
    };
    window.addEventListener("beforeunload", handleBeforeUnload);
    return () => window.removeEventListener("beforeunload", handleBeforeUnload);
  }, [isDirty]);

  const requestClose = () => {
    if (isDirty && submitFetcher.state === "idle" && !submitFetcher.data?.ok) {
      setConfirmDiscardOpen(true);
      return;
    }
    onClose();
  };

  const handleProviderChange = (next: string) => {
    setProvider(next);
    if (DEFAULT_MODELS[next]) {
      setModel(DEFAULT_MODELS[next]);
    }
  };

  const firstPath =
    filePathsText
      .split(/\r?\n|,/)
      .map((s) => s.trim())
      .find(Boolean) || "";
  const busy = submitFetcher.state !== "idle";

  return (
    <>
      <Sheet
        open
        onOpenChange={(nextOpen) => {
          if (!nextOpen) requestClose();
        }}
      >
        <SheetContent side="right" closeLabel="Close submit drawer">
          <SheetHeader>
            <SheetTitle id="submit-drawer-title">
              <Plus className="size-4" aria-hidden="true" />
              Dispatch New Ticket
            </SheetTitle>
            <SheetDescription>
              Queue a new autonomous PR workflow. Agent routing defaults to Auto allocation rules.
            </SheetDescription>
          </SheetHeader>

          <SheetBody>
            {submitFetcher.data?.error && (
              <Alert variant="danger" role="alert">
                <AlertDescription>{submitFetcher.data.error}</AlertDescription>
              </Alert>
            )}

            <submitFetcher.Form
              method="post"
              action="/tickets"
              id="submit-ticket-form"
              className="flex flex-col gap-3.5"
            >
              <input type="hidden" name="intent" value="create_ticket" />

              <FieldGroup>
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <Field>
                    <FieldLabel htmlFor="ticket-repo-id">Repository</FieldLabel>
                    <NativeSelect
                      id="ticket-repo-id"
                      name="repo_id"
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
                    </NativeSelect>
                  </Field>
                  <Field>
                    <FieldLabel htmlFor="ticket-mode">Workflow Track</FieldLabel>
                    <NativeSelect id="ticket-mode" name="mode" defaultValue="planned">
                      <option value="planned">planned (Draft DLT-* PR → Approval → Build)</option>
                      <option value="direct">direct (Localized fix, skip Draft DLT-*)</option>
                      <option value="exploration">exploration (Isolated EXP-* spike)</option>
                    </NativeSelect>
                  </Field>
                </div>

                <Field>
                  <FieldLabel htmlFor="ticket-title">Ticket Title</FieldLabel>
                  <Input
                    id="ticket-title"
                    name="title"
                    type="text"
                    placeholder="e.g. Add idempotency validation to intake handler…"
                    autoComplete="off"
                    maxLength={300}
                    required
                    value={title}
                    onChange={(e) => setTitle(e.target.value)}
                  />
                </Field>

                <Field>
                  <FieldLabel htmlFor="ticket-body">Specification / Task Brief</FieldLabel>
                  <Textarea
                    id="ticket-body"
                    name="body"
                    placeholder="Acceptance criteria, target capabilities, or issue context…"
                    value={body}
                    onChange={(e) => setBody(e.target.value)}
                  />
                </Field>

                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <Field>
                    <FieldLabel htmlFor="ticket-domain-tag">Domain Tag (optional)</FieldLabel>
                    <Input
                      id="ticket-domain-tag"
                      name="domain_tag"
                      type="text"
                      maxLength={80}
                      placeholder="e.g. auth, billing"
                      autoComplete="off"
                      value={domainTag}
                      onChange={(e) => setDomainTag(e.target.value)}
                    />
                  </Field>
                  <Field>
                    <FieldLabel htmlFor="ticket-labels">Labels (comma-separated)</FieldLabel>
                    <Input
                      id="ticket-labels"
                      name="labels"
                      type="text"
                      placeholder="e.g. security, urgent"
                      autoComplete="off"
                      value={labelsText}
                      onChange={(e) => setLabelsText(e.target.value)}
                    />
                  </Field>
                </div>

                <Field>
                  <FieldLabel htmlFor="ticket-routing-mode">Agent &amp; Provider Routing</FieldLabel>
                  <NativeSelect
                    id="ticket-routing-mode"
                    name="routing_mode"
                    value={providerMode}
                    onChange={(e) => setProviderMode(e.target.value as "auto" | "manual")}
                  >
                    <option value="auto">Auto (use priority allocation rules)</option>
                    <option value="manual">Manual fallback provider &amp; model</option>
                  </NativeSelect>
                  <FieldDescription>
                    In Auto mode, PostgreSQL allocation rules pick the agent, harness, and MCP
                    allowlist for every stage.
                  </FieldDescription>
                </Field>

                {providerMode === "manual" && (
                  providers.length === 0 ? (
                    <Alert variant="warning" role="status">
                      <AlertDescription>
                        No providers are configured yet. Add one under{" "}
                        <strong>Agents → Providers &amp; Concurrency</strong> or switch back to Auto
                        routing.
                      </AlertDescription>
                    </Alert>
                  ) : (
                    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                      <Field>
                        <FieldLabel htmlFor="ticket-provider">Model Provider Queue</FieldLabel>
                        <NativeSelect
                          id="ticket-provider"
                          name="provider"
                          value={provider}
                          onChange={(e) => handleProviderChange(e.target.value)}
                          required
                        >
                          {providers.map((p) => (
                            <option key={p} value={p}>
                              {p} (cap {config?.x_eidos.providers[p]?.max_concurrent_runs ?? "—"})
                            </option>
                          ))}
                        </NativeSelect>
                      </Field>
                      <Field>
                        <FieldLabel htmlFor="ticket-model">Model Identifier</FieldLabel>
                        <Input
                          id="ticket-model"
                          name="model"
                          type="text"
                          className="font-mono text-[12.5px]"
                          spellCheck={false}
                          autoComplete="off"
                          value={model}
                          onChange={(e) => setModel(e.target.value)}
                          required
                        />
                      </Field>
                    </div>
                  )
                )}

                {agents.length > 0 && (
                  <details className="rounded-sm border border-border bg-secondary p-2.5">
                    <summary className="cursor-pointer text-xs font-semibold text-foreground">
                      Per-stage agent overrides (optional)
                    </summary>
                    <div className="mt-2.5 grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                      {OVERRIDE_STAGES.map((stage) => {
                        const role = STAGE_TO_AGENT_ROLE[stage];
                        const matching = agents.filter((a) => a.enabled && a.role === role);
                        return (
                          <Field key={stage}>
                            <FieldLabel htmlFor={`override-${stage}`} className="mono text-[11px]">
                              {stage} ({role})
                            </FieldLabel>
                            <NativeSelect
                              id={`override-${stage}`}
                              name={`override_${stage}`}
                              defaultValue=""
                            >
                              <option value="">Auto</option>
                              {matching.map((a) => (
                                <option key={a.id} value={a.id}>
                                  {a.slug} (v{a.version})
                                </option>
                              ))}
                            </NativeSelect>
                          </Field>
                        );
                      })}
                    </div>
                  </details>
                )}

                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <Field>
                    <FieldLabel htmlFor="ticket-priority">Priority (lower = higher)</FieldLabel>
                    <Input
                      id="ticket-priority"
                      name="priority"
                      type="number"
                      className="font-mono text-[12.5px]"
                      defaultValue={100}
                      min={1}
                      max={1000}
                    />
                  </Field>
                  <Field>
                    <FieldLabel htmlFor="ticket-file-paths">Target Paths (one per line)</FieldLabel>
                    <Textarea
                      id="ticket-file-paths"
                      name="file_paths"
                      className="min-h-[62px] font-mono text-xs"
                      placeholder="apps/intake/src/intake/api/app.py…"
                      spellCheck={false}
                      autoComplete="off"
                      value={filePathsText}
                      onChange={(e) => setFilePathsText(e.target.value)}
                    />
                  </Field>
                </div>

                <BlastRadiusPreview repoId={repoId} fallbackTarget={firstPath} />
              </FieldGroup>

              <div className="flex items-center justify-end gap-2 pt-1">
                <Button type="button" variant="outline" onClick={requestClose}>
                  Cancel
                </Button>
                <Button id="submit-ticket-btn" type="submit" variant="default" disabled={busy}>
                  <Plus data-icon="inline-start" />
                  {busy ? "Dispatching…" : "Dispatch Ticket"}
                </Button>
              </div>
            </submitFetcher.Form>
          </SheetBody>
        </SheetContent>
      </Sheet>

      <AlertDialog open={confirmDiscardOpen} onOpenChange={setConfirmDiscardOpen}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Discard unsaved ticket draft?</AlertDialogTitle>
            <AlertDialogDescription>
              Closing this drawer will discard the title, brief, or target paths you entered.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Keep editing</AlertDialogCancel>
            <AlertDialogAction
              onClick={() => {
                setConfirmDiscardOpen(false);
                onClose();
              }}
            >
              Discard Draft
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}
