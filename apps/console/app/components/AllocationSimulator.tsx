import { Play } from "lucide-react";
import { useState } from "react";

import { Alert, AlertDescription } from "~/components/ui/alert";
import { Badge } from "~/components/ui/badge";
import { Button } from "~/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "~/components/ui/card";
import { Field, FieldGroup, FieldLabel } from "~/components/ui/field";
import { Input } from "~/components/ui/input";
import { NativeSelect } from "~/components/ui/native-select";
import {
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableHeader,
  TableRow,
} from "~/components/ui/table";
import type {
  AllocationPreviewPayload,
  AllocationStage,
  ManagedRepoRecord,
  TicketMode,
} from "~/lib/types";

const STAGES: readonly AllocationStage[] = ["triage", "research", "plan", "build", "review"];

export function AllocationSimulator({ repos }: { repos: ManagedRepoRecord[] }) {
  const [repoId, setRepoId] = useState(repos[0] ? String(repos[0].id) : "");
  const [mode, setMode] = useState<TicketMode>("planned");
  const [domainTag, setDomainTag] = useState("");
  const [labelsText, setLabelsText] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<AllocationPreviewPayload | null>(null);

  const runSimulation = async () => {
    setLoading(true);
    setError(null);
    try {
      const labels = labelsText
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      const res = await fetch("/api/allocations/preview", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          repo_id: repoId ? Number(repoId) : null,
          mode,
          domain_tag: domainTag.trim() || null,
          labels,
        }),
      });
      const data = (await res.json()) as AllocationPreviewPayload & { error?: string };
      if (!res.ok) {
        throw new Error(data.error || `Preview failed (HTTP ${res.status})`);
      }
      setResult(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Allocation preview failed.");
      setResult(null);
    } finally {
      setLoading(false);
    }
  };

  return (
    <Card>
      <CardHeader>
        <CardTitle>Allocation Preview Simulator</CardTitle>
        <CardDescription>
          Simulate which priority rule and versioned agent profile will execute each stage for a
          hypothetical ticket.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3.5">
        <FieldGroup>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <Field>
              <FieldLabel htmlFor="sim-repo">Repository</FieldLabel>
              <NativeSelect
                id="sim-repo"
                value={repoId}
                onChange={(e) => setRepoId(e.target.value)}
              >
                <option value="">Any repository</option>
                {repos.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.slug}
                  </option>
                ))}
              </NativeSelect>
            </Field>
            <Field>
              <FieldLabel htmlFor="sim-mode">Workflow Mode</FieldLabel>
              <NativeSelect
                id="sim-mode"
                value={mode}
                onChange={(e) => setMode(e.target.value as TicketMode)}
              >
                <option value="planned">planned</option>
                <option value="direct">direct</option>
                <option value="exploration">exploration</option>
              </NativeSelect>
            </Field>
            <Field>
              <FieldLabel htmlFor="sim-domain">Domain Tag</FieldLabel>
              <Input
                id="sim-domain"
                placeholder="e.g. auth, billing…"
                value={domainTag}
                onChange={(e) => setDomainTag(e.target.value)}
              />
            </Field>
            <Field>
              <FieldLabel htmlFor="sim-labels">Labels (comma-separated)</FieldLabel>
              <Input
                id="sim-labels"
                placeholder="e.g. security, urgent"
                value={labelsText}
                onChange={(e) => setLabelsText(e.target.value)}
              />
            </Field>
          </div>
        </FieldGroup>

        <div>
          <Button
            id="run-allocation-sim-btn"
            type="button"
            size="sm"
            onClick={runSimulation}
            disabled={loading}
          >
            <Play data-icon="inline-start" />
            {loading ? "Simulating…" : "Simulate Allocation"}
          </Button>
        </div>

        {error && (
          <Alert variant="danger" role="alert">
            <AlertDescription>{error}</AlertDescription>
          </Alert>
        )}

        {result && (
          <TableContainer>
            <Table>
              <TableHeader>
                <TableRow className="hover:bg-transparent">
                  <TableHead>Stage</TableHead>
                  <TableHead>Winning Rule</TableHead>
                  <TableHead>Agent</TableHead>
                  <TableHead>Harness / Provider / Model</TableHead>
                  <TableHead>MCPs</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {STAGES.map((st) => {
                  const match = result.matches[st];
                  return (
                    <TableRow key={st}>
                      <TableCell className="mono font-semibold">{st}</TableCell>
                      <TableCell className="mono text-xs text-muted-foreground">
                        {match?.rule ? `#${match.rule.id} (prio ${match.rule.priority})` : "fallback"}
                      </TableCell>
                      <TableCell>
                        {match?.agent ? (
                          <div className="flex items-center gap-1.5">
                            <span className="mono font-medium">{match.agent.slug}</span>
                            <Badge variant="neutral">v{match.agent.version}</Badge>
                            {match.agent.has_mutating_warning && (
                              <Badge variant="warning">mutating</Badge>
                            )}
                          </div>
                        ) : (
                          <span className="text-xs text-muted-foreground">none (skip/fallback)</span>
                        )}
                      </TableCell>
                      <TableCell className="mono text-xs">
                        {match?.agent
                          ? `${match.agent.harness_name} · ${match.agent.provider_name ?? "unset"} / ${match.agent.model ?? "unset"}`
                          : "—"}
                      </TableCell>
                      <TableCell className="mono text-xs">
                        {match?.agent ? `${match.agent.mcps.length} attached` : "—"}
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </TableContainer>
        )}
      </CardContent>
    </Card>
  );
}
