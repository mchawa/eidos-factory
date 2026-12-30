import {
  AlertTriangle,
  CheckCircle2,
  KeyRound,
  Plus,
  Shield,
  ShieldAlert,
  Trash2,
} from "lucide-react";
import { useEffect, useId, useMemo, useState } from "react";
import { useFetcher } from "react-router";

import type { Route } from "./+types/tokens";
import { ConfirmActionButton } from "~/components/ConfirmActionButton";
import { CopySnippetButton } from "~/components/CopySnippetButton";
import { StatusBadge } from "~/components/StatusBadge";
import { Alert, AlertDescription } from "~/components/ui/alert";
import { Badge } from "~/components/ui/badge";
import { Button } from "~/components/ui/button";
import {
  Card,
  CardAction,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "~/components/ui/card";
import { Empty, EmptyDescription } from "~/components/ui/empty";
import {
  Field,
  FieldDescription,
  FieldGroup,
  FieldLabel,
  FieldLegend,
  FieldSet,
} from "~/components/ui/field";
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
import {
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableHeader,
  TableRow,
} from "~/components/ui/table";
import { ApiIndexError, createApiIndexClient, rethrowIfAuthError } from "~/lib/api.server";
import { formatNumber, formatRelativeAge } from "~/lib/format";
import { requireAdminSession } from "~/lib/session.server";
import type {
  AdminRepoItem,
  ApiTokenRecord,
  ApiTokenRole,
  ApiTokenScopeMode,
  CreateTokenResult,
} from "~/lib/types";
import { parseIntStrict } from "~/lib/validation";

export const meta: Route.MetaFunction = ({ loaderData }) => [
  {
    title:
      loaderData && Array.isArray(loaderData.tokens)
        ? `API Tokens (${loaderData.tokens.length}) — Eidos Remote Index Console`
        : "API Tokens — Eidos Remote Index Console",
  },
  {
    name: "description",
    content:
      "Create and revoke PostgreSQL SHA-256 repo-scoped read and admin API tokens with reveal-once delivery.",
  },
];

export async function loader({ request }: Route.LoaderArgs) {
  const session = requireAdminSession(request);
  const client = createApiIndexClient({
    apiToken: session.token,
    actor: session.actor,
  });

  try {
    const [tokensRes, reposRes] = await Promise.all([
      client.listTokens(),
      client.listRepos({ limit: 500, offset: 0 }).catch(() => ({
        items: [] as AdminRepoItem[],
        total: 0,
        limit: 500,
        offset: 0,
      })),
    ]);

    return {
      tokens: tokensRes.items,
      repos: reposRes.items,
      serverNowMs: Date.now(),
    };
  } catch (err) {
    rethrowIfAuthError(err, request);
    throw err;
  }
}

export interface TokensActionResult {
  ok?: boolean;
  message?: string;
  error?: string;
  createdToken?: CreateTokenResult;
}

export async function action({ request }: Route.ActionArgs) {
  const session = requireAdminSession(request);
  const formData = await request.formData();
  const intent = String(formData.get("intent") ?? "").trim();
  const client = createApiIndexClient({
    apiToken: session.token,
    actor: session.actor,
  });

  try {
    if (intent === "create_token") {
      const name = String(formData.get("name") ?? "").trim();
      if (!name || name.length > 120) {
        return Response.json(
          { error: "Token name is required (1..120 characters)." },
          { status: 400 },
        );
      }

      const roleRaw = String(formData.get("role") ?? "read").trim();
      if (roleRaw !== "read" && roleRaw !== "admin") {
        return Response.json({ error: "role must be 'read' or 'admin'." }, { status: 400 });
      }
      const role: ApiTokenRole = roleRaw;

      const scopeRaw = String(formData.get("scope_mode") ?? "all_repos").trim();
      if (scopeRaw !== "all_repos" && scopeRaw !== "selected_repos") {
        return Response.json(
          { error: "scope_mode must be 'all_repos' or 'selected_repos'." },
          { status: 400 },
        );
      }
      const scopeMode: ApiTokenScopeMode = scopeRaw;

      if (role === "admin" && scopeMode === "selected_repos") {
        return Response.json(
          { error: "Admin tokens must use 'all_repos' scope." },
          { status: 400 },
        );
      }

      const repoIds: number[] = [];
      if (scopeMode === "selected_repos") {
        const rawIds = formData.getAll("repo_ids");
        for (const rawId of rawIds) {
          const parsed = parseIntStrict(rawId, { min: 1 });
          if (parsed === null) {
            return Response.json({ error: "Invalid repository ID selected." }, { status: 400 });
          }
          if (!repoIds.includes(parsed)) {
            repoIds.push(parsed);
          }
        }
        if (repoIds.length === 0) {
          return Response.json(
            { error: "Select at least one repository when using 'selected_repos' scope." },
            { status: 400 },
          );
        }
      }

      const rawRate = String(formData.get("rate_limit_rpm") ?? "").trim();
      let rateLimitRpm: number | null = null;
      if (rawRate) {
        const parsedRate = parseIntStrict(rawRate, { min: 1, max: 100_000 });
        if (parsedRate === null) {
          return Response.json(
            { error: "rate_limit_rpm must be blank or an integer between 1 and 100000." },
            { status: 400 },
          );
        }
        rateLimitRpm = parsedRate;
      }

      const rawExpDays = String(formData.get("expires_in_days") ?? "").trim();
      let expiresAt: string | null = null;
      if (rawExpDays) {
        const parsedDays = parseIntStrict(rawExpDays, { min: 1, max: 3650 });
        if (parsedDays === null) {
          return Response.json(
            { error: "expires_in_days must be blank or an integer between 1 and 3650." },
            { status: 400 },
          );
        }
        expiresAt = new Date(Date.now() + parsedDays * 86_400_000).toISOString();
      }

      const created = await client.createToken({
        name,
        role,
        scope_mode: scopeMode,
        repo_ids: scopeMode === "selected_repos" ? repoIds : [],
        rate_limit_rpm: rateLimitRpm,
        expires_at: expiresAt,
      });

      return {
        ok: true,
        message: `Created ${role} API token '${created.token.name}'. Copy the plaintext secret below now — it will never be shown again.`,
        createdToken: created,
      } satisfies TokensActionResult;
    }

    if (intent === "revoke_token") {
      const tokenId = parseIntStrict(formData.get("token_id"), { min: 1 });
      if (tokenId === null) {
        return Response.json({ error: "token_id must be a positive integer." }, { status: 400 });
      }
      await client.revokeToken(tokenId);
      return {
        ok: true,
        message: `Revoked API token #${tokenId}.`,
      } satisfies TokensActionResult;
    }

    return Response.json({ error: `Unsupported action: ${intent}` }, { status: 400 });
  } catch (err) {
    rethrowIfAuthError(err, request);
    const message = err instanceof ApiIndexError ? err.message : "Token operation failed.";
    return Response.json(
      { error: message },
      { status: err instanceof ApiIndexError ? err.status : 500 },
    );
  }
}

function getTokenStatus(token: ApiTokenRecord, nowMs: number): "active" | "revoked" | "expired" {
  if (token.revoked_at) return "revoked";
  if (token.expires_at) {
    const expMs = Date.parse(token.expires_at);
    if (!Number.isNaN(expMs) && expMs <= nowMs) return "expired";
  }
  return "active";
}

function CreateTokenSheet({
  repos,
  onCreated,
  onClose,
}: {
  repos: AdminRepoItem[];
  onCreated: (created: CreateTokenResult, message: string) => void;
  onClose: () => void;
}) {
  const fetcher = useFetcher<TokensActionResult>();
  const [role, setRole] = useState<ApiTokenRole>("read");
  const [scopeMode, setScopeMode] = useState<ApiTokenScopeMode>("all_repos");
  const [selectedRepoIds, setSelectedRepoIds] = useState<Set<number>>(new Set());
  const [repoSearch, setRepoSearch] = useState("");
  const busy = fetcher.state !== "idle";

  useEffect(() => {
    if (fetcher.state === "idle" && fetcher.data?.ok && fetcher.data.createdToken) {
      onCreated(
        fetcher.data.createdToken,
        fetcher.data.message ?? "API token created.",
      );
      onClose();
    }
  }, [fetcher.state, fetcher.data, onCreated, onClose]);

  const filteredRepos = useMemo(() => {
    const q = repoSearch.trim().toLowerCase();
    if (!q) return repos;
    return repos.filter(
      (r) => r.slug.toLowerCase().includes(q) || String(r.id) === q,
    );
  }, [repos, repoSearch]);

  const toggleRepo = (id: number) => {
    setSelectedRepoIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const effectiveScopeMode: ApiTokenScopeMode = role === "admin" ? "all_repos" : scopeMode;

  return (
    <Sheet open onOpenChange={(open) => !open && onClose()}>
      <SheetContent side="right" closeLabel="Close create token drawer">
        <SheetHeader>
          <SheetTitle>
            <KeyRound className="size-4" aria-hidden="true" />
            Create Scoped API Token
          </SheetTitle>
          <SheetDescription>
            Raw tokens are hashed with SHA-256 in PostgreSQL and revealed exactly once upon
            creation.
          </SheetDescription>
        </SheetHeader>
        <SheetBody>
          {fetcher.data?.error && (
            <Alert variant="danger" role="alert" id="create-token-error">
              <AlertDescription>{fetcher.data.error}</AlertDescription>
            </Alert>
          )}
          <fetcher.Form method="post" action="/tokens" className="flex flex-col gap-4">
            <input type="hidden" name="intent" value="create_token" />
            <FieldGroup>
              <Field>
                <FieldLabel htmlFor="token-name">Token Name</FieldLabel>
                <Input
                  id="token-name"
                  name="name"
                  placeholder="ci-payments-reader"
                  autoCorrect="off"
                  spellCheck={false}
                  required
                />
              </Field>

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <Field>
                  <FieldLabel htmlFor="token-role">Role</FieldLabel>
                  <NativeSelect
                    id="token-role"
                    name="role"
                    value={role}
                    onChange={(e) => {
                      const next = e.target.value as ApiTokenRole;
                      setRole(next);
                      if (next === "admin") {
                        setScopeMode("all_repos");
                      }
                    }}
                  >
                    <option value="read">Read (snapshots &amp; /v1/embed)</option>
                    <option value="admin">Admin (full /v1/admin/* access)</option>
                  </NativeSelect>
                </Field>

                <Field>
                  <FieldLabel htmlFor="token-scope-mode">Repository Scope</FieldLabel>
                  <NativeSelect
                    id="token-scope-mode"
                    name="scope_mode"
                    value={effectiveScopeMode}
                    onChange={(e) => setScopeMode(e.target.value as ApiTokenScopeMode)}
                    disabled={role === "admin"}
                  >
                    <option value="all_repos">All Repositories</option>
                    <option value="selected_repos">Selected Repositories</option>
                  </NativeSelect>
                  {role === "admin" && (
                    <>
                      <input type="hidden" name="scope_mode" value="all_repos" />
                      <FieldDescription>
                        Admin tokens always apply to all repositories.
                      </FieldDescription>
                    </>
                  )}
                </Field>
              </div>

              {role === "read" && effectiveScopeMode === "selected_repos" && (
                <FieldSet>
                  <FieldLegend>
                    Allowed Repositories ({selectedRepoIds.size} selected)
                  </FieldLegend>
                  {Array.from(selectedRepoIds).map((id) => (
                    <input key={id} type="hidden" name="repo_ids" value={String(id)} />
                  ))}
                  <div className="flex flex-wrap items-center gap-2">
                    <Input
                      id="token-repo-search"
                      type="search"
                      className="h-8 flex-1 font-mono text-xs"
                      placeholder="Filter repositories by slug…"
                      value={repoSearch}
                      onChange={(e) => setRepoSearch(e.target.value)}
                    />
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={() =>
                        setSelectedRepoIds((prev) => {
                          const next = new Set(prev);
                          for (const r of filteredRepos) next.add(r.id);
                          return next;
                        })
                      }
                    >
                      Select All
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      onClick={() => setSelectedRepoIds(new Set())}
                    >
                      Clear
                    </Button>
                  </div>
                  <div className="max-h-48 overflow-y-auto overscroll-contain rounded-sm border border-border bg-secondary p-2">
                    {filteredRepos.length === 0 ? (
                      <p className="m-0 py-2 text-center text-xs text-muted-foreground">
                        No repositories available.
                      </p>
                    ) : (
                      <div className="flex flex-col gap-1">
                        {filteredRepos.map((repo) => (
                          <label
                            key={repo.id}
                            className="flex cursor-pointer items-center justify-between gap-2 rounded-sm px-2 py-1 text-xs hover:bg-accent"
                          >
                            <span className="flex min-w-0 items-center gap-2">
                              <input
                                type="checkbox"
                                checked={selectedRepoIds.has(repo.id)}
                                onChange={() => toggleRepo(repo.id)}
                                className="accent-primary"
                              />
                              <span className="mono truncate text-foreground">{repo.slug}</span>
                            </span>
                            <span className="mono text-[11px] text-muted-foreground">
                              #{repo.id}
                            </span>
                          </label>
                        ))}
                      </div>
                    )}
                  </div>
                </FieldSet>
              )}

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <Field>
                  <FieldLabel htmlFor="token-rate-limit">Rate Limit (RPM, Optional)</FieldLabel>
                  <Input
                    id="token-rate-limit"
                    name="rate_limit_rpm"
                    type="number"
                    min={1}
                    max={100000}
                    className="font-mono text-xs"
                    placeholder="Use server default"
                  />
                </Field>
                <Field>
                  <FieldLabel htmlFor="token-expires-days">Expires In (Days, Optional)</FieldLabel>
                  <Input
                    id="token-expires-days"
                    name="expires_in_days"
                    type="number"
                    min={1}
                    max={3650}
                    className="font-mono text-xs"
                    placeholder="Never expires"
                  />
                </Field>
              </div>
            </FieldGroup>

            <div className="flex items-center justify-end gap-2 border-t border-border pt-3">
              <Button type="button" variant="outline" size="sm" onClick={onClose}>
                Cancel
              </Button>
              <Button
                id="create-token-submit-btn"
                type="submit"
                variant="default"
                size="sm"
                disabled={
                  busy ||
                  (role === "read" &&
                    effectiveScopeMode === "selected_repos" &&
                    selectedRepoIds.size === 0)
                }
              >
                <KeyRound data-icon="inline-start" />
                {busy ? "Creating…" : "Create Token"}
              </Button>
            </div>
          </fetcher.Form>
        </SheetBody>
      </SheetContent>
    </Sheet>
  );
}

export default function ApiTokensPage({ loaderData }: Route.ComponentProps) {
  const { tokens, repos, serverNowMs } = loaderData;
  const revokeFetcher = useFetcher<TokensActionResult>();
  const [createOpen, setCreateOpen] = useState(false);
  const [revealedToken, setRevealedToken] = useState<CreateTokenResult | null>(null);
  const [banner, setBanner] = useState<{ kind: "success" | "danger"; text: string } | null>(null);
  const tokensHeadingId = useId();

  useEffect(() => {
    if (revokeFetcher.state === "idle" && revokeFetcher.data) {
      if (revokeFetcher.data.error) {
        setBanner({ kind: "danger", text: revokeFetcher.data.error });
      } else if (revokeFetcher.data.message) {
        setBanner({ kind: "success", text: revokeFetcher.data.message });
      }
    }
  }, [revokeFetcher.state, revokeFetcher.data]);

  const repoSlugMap = useMemo(() => {
    const map = new Map<number, string>();
    for (const r of repos) map.set(r.id, r.slug);
    return map;
  }, [repos]);

  return (
    <>
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="m-0 text-[21px] font-semibold tracking-[-0.02em] text-foreground">
            API Tokens
          </h1>
          <p className="m-0 mt-1 text-[13px] text-ink-secondary">
            Issue least-privilege repo-scoped <code className="mono">read</code> tokens for
            developer machines &amp; CI, or <code className="mono">admin</code> tokens for
            automation.
          </p>
        </div>
        <Button
          id="create-token-open-btn"
          type="button"
          variant="default"
          size="sm"
          onClick={() => setCreateOpen(true)}
        >
          <Plus data-icon="inline-start" />
          Create API Token
        </Button>
      </div>

      {banner && (
        <Alert
          id="tokens-feedback"
          variant={banner.kind}
          role={banner.kind === "danger" ? "alert" : "status"}
        >
          {banner.kind === "success" ? <CheckCircle2 /> : <AlertTriangle />}
          <AlertDescription>{banner.text}</AlertDescription>
        </Alert>
      )}

      {/* Reveal-Once Plaintext Token Delivery Panel */}
      {revealedToken && (
        <Card
          id="reveal-once-token-panel"
          role="region"
          aria-label="New API token secret"
          className="border-warning"
        >
          <CardHeader>
            <CardTitle className="text-warning">
              <ShieldAlert />
              Reveal-Once Secret for &ldquo;{revealedToken.token.name}&rdquo;
            </CardTitle>
            <CardAction>
              <Button
                id="dismiss-revealed-token-btn"
                type="button"
                variant="outline"
                size="sm"
                onClick={() => setRevealedToken(null)}
              >
                I have saved this token
              </Button>
            </CardAction>
          </CardHeader>
          <CardContent className="flex flex-col gap-3">
            <Alert variant="warning" role="status">
              <AlertTriangle />
              <AlertDescription>
                Copy this plaintext token now. Only its SHA-256 hash is stored in PostgreSQL — it
                cannot be retrieved again after closing this panel.
              </AlertDescription>
            </Alert>
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-sm border border-border bg-secondary px-3 py-2.5">
              <code
                id="revealed-plaintext-token"
                className="mono min-w-0 flex-1 break-all text-xs font-semibold text-foreground"
              >
                {revealedToken.plaintext_token}
              </code>
              <CopySnippetButton
                id="copy-plaintext-token-btn"
                text={revealedToken.plaintext_token}
                ariaLabel="Copy plaintext API token"
                label="Copy Token"
              />
            </div>
            {revealedToken.token.role === "read" && (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-sm border border-border bg-secondary px-3 py-2">
                <code className="mono min-w-0 flex-1 break-all text-xs text-ink-secondary">
                  {`export EIDOS_INDEX_REMOTE_TOKEN="${revealedToken.plaintext_token}"`}
                </code>
                <CopySnippetButton
                  id="copy-export-token-btn"
                  text={`export EIDOS_INDEX_REMOTE_TOKEN="${revealedToken.plaintext_token}"`}
                  ariaLabel="Copy export command"
                  label="Copy Export"
                />
              </div>
            )}
          </CardContent>
        </Card>
      )}

      <Card>
        <CardHeader>
          <CardTitle id={tokensHeadingId}>
            <KeyRound />
            Managed API Tokens ({formatNumber(tokens.length)})
          </CardTitle>
          <CardAction>
            <Badge variant="success">
              <Shield />
              SHA-256 hashed at rest
            </Badge>
          </CardAction>
        </CardHeader>

        <TableContainer tabIndex={0} role="region" aria-labelledby={tokensHeadingId}>
          {tokens.length === 0 ? (
            <Empty>
              <EmptyDescription>
                No DB-managed API tokens created yet. Click Create API Token to provision a scoped
                read or admin token.
              </EmptyDescription>
            </Empty>
          ) : (
            <Table>
              <TableHeader>
                <TableRow className="hover:bg-transparent">
                  <TableHead>Name &amp; Prefix</TableHead>
                  <TableHead>Role</TableHead>
                  <TableHead>Repository Scope</TableHead>
                  <TableHead>Rate Limit</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead>Last Used / Expires</TableHead>
                  <TableHead>Actions</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {tokens.map((tok) => {
                  const status = getTokenStatus(tok, serverNowMs);
                  const isRevoked = Boolean(tok.revoked_at);
                  const scopedSlugs = tok.repo_ids.map(
                    (rid) => repoSlugMap.get(rid) ?? `#${rid}`,
                  );

                  return (
                    <TableRow key={tok.id}>
                      <TableCell>
                        <div className="flex flex-col gap-0.5">
                          <span className="font-semibold text-foreground">{tok.name}</span>
                          <code className="mono text-xs text-muted-foreground">
                            {tok.token_prefix}… · by {tok.created_by}
                          </code>
                        </div>
                      </TableCell>
                      <TableCell>
                        <StatusBadge value={tok.role} />
                      </TableCell>
                      <TableCell>
                        {tok.scope_mode === "all_repos" ? (
                          <Badge variant="neutral">all repos</Badge>
                        ) : (
                          <div className="flex flex-wrap items-center gap-1">
                            <Badge variant="info">
                              {tok.repo_ids.length} repo{tok.repo_ids.length === 1 ? "" : "s"}
                            </Badge>
                            {scopedSlugs.slice(0, 2).map((slug) => (
                              <span
                                key={slug}
                                className="mono text-[11px] text-muted-foreground"
                              >
                                {slug}
                              </span>
                            ))}
                            {scopedSlugs.length > 2 && (
                              <span className="mono text-[11px] text-muted-foreground">
                                +{scopedSlugs.length - 2} more
                              </span>
                            )}
                          </div>
                        )}
                      </TableCell>
                      <TableCell className="mono text-xs text-ink-secondary">
                        {tok.rate_limit_rpm ? `${formatNumber(tok.rate_limit_rpm)} rpm` : "Default"}
                      </TableCell>
                      <TableCell>
                        <StatusBadge value={status} />
                      </TableCell>
                      <TableCell>
                        <div className="flex flex-col gap-0.5 font-mono text-xs">
                          <span className="text-foreground">
                            used: {tok.last_used_at ? formatRelativeAge(tok.last_used_at, serverNowMs) : "never"}
                          </span>
                          <span className="text-[11px] text-muted-foreground">
                            exp: {tok.expires_at ? formatRelativeAge(tok.expires_at, serverNowMs) : "never"}
                          </span>
                        </div>
                      </TableCell>
                      <TableCell>
                        <ConfirmActionButton
                          id={`revoke-token-${tok.id}-btn`}
                          triggerLabel={isRevoked ? "Revoked" : "Revoke"}
                          triggerIcon={<Trash2 data-icon="inline-start" />}
                          variant="destructive"
                          size="sm"
                          disabled={isRevoked || revokeFetcher.state !== "idle"}
                          dialogTitle={`Revoke API token '${tok.name}'?`}
                          dialogDescription="Immediately invalidates this token for all snapshot, embedding, and admin requests. This cannot be undone."
                          confirmLabel="Revoke Token"
                          onConfirm={() => {
                            const fd = new FormData();
                            fd.set("intent", "revoke_token");
                            fd.set("token_id", String(tok.id));
                            revokeFetcher.submit(fd, { method: "post", action: "/tokens" });
                          }}
                        />
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          )}
        </TableContainer>
      </Card>

      {createOpen && (
        <CreateTokenSheet
          repos={repos}
          onCreated={(created, message) => {
            setRevealedToken(created);
            setBanner({ kind: "success", text: message });
          }}
          onClose={() => setCreateOpen(false)}
        />
      )}
    </>
  );
}
