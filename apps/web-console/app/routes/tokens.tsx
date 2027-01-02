import {
  AlertTriangle,
  CheckCircle2,
  KeyRound,
  Plus,
  Search,
  Shield,
  ShieldAlert,
  Trash2,
} from "lucide-react";
import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { useFetcher, useSearchParams } from "react-router";

import type { Route } from "./+types/tokens";
import { ConfirmActionButton } from "~/components/ConfirmActionButton";
import { ConsoleRouteErrorBoundary } from "~/components/ConsoleErrorPanel";
import { CopySnippetButton } from "~/components/CopySnippetButton";
import { StatusBadge } from "~/components/StatusBadge";
import { Alert, AlertDescription } from "~/components/ui/alert";
import { Badge } from "~/components/ui/badge";
import { Button } from "~/components/ui/button";
import {
  Card,
  CardAction,
  CardContent,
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
import { assertSameOriginMutation, requireAdminSession } from "~/lib/session.server";
import type {
  AdminRepoItem,
  ApiTokenRecord,
  ApiTokenRole,
  ApiTokenScopeMode,
  CreateTokenResult,
} from "~/lib/types";
import { parseIntStrict } from "~/lib/validation";

export { ConsoleRouteErrorBoundary as ErrorBoundary };

const TOKEN_PAGE_SIZE = 50;
const REPO_SELECTOR_PAGE_SIZE = 50;

export type TokenStatusFilter = "all" | "active";

const NO_STORE_HEADERS = {
  "Cache-Control": "no-store",
  Pragma: "no-cache",
} as const;

export const meta: Route.MetaFunction = ({ loaderData }) => {
  const count =
    loaderData && typeof loaderData.total === "number"
      ? loaderData.total
      : loaderData && Array.isArray(loaderData.tokens)
        ? loaderData.tokens.length
        : null;
  return [
    {
      title:
        count !== null
          ? `API Tokens (${count}) — Eidos Remote Index Console`
          : "API Tokens — Eidos Remote Index Console",
    },
    {
      name: "description",
      content:
        "Create and revoke PostgreSQL SHA-256 repo-scoped read and admin API tokens with reveal-once delivery.",
    },
  ];
};

export async function loader({ request }: Route.LoaderArgs) {
  const session = requireAdminSession(request);
  const url = new URL(request.url);
  const rawStatus = (url.searchParams.get("status") ?? "").trim().toLowerCase();
  const statusFilter: TokenStatusFilter = rawStatus === "active" ? "active" : "all";
  const page = Math.max(
    1,
    parseIntStrict(url.searchParams.get("page"), { min: 1, defaultValue: 1 }) ?? 1,
  );
  const offset = (page - 1) * TOKEN_PAGE_SIZE;

  const repoQuery = (url.searchParams.get("repo_q") ?? "").trim();
  const repoPage = Math.max(
    1,
    parseIntStrict(url.searchParams.get("repo_page"), { min: 1, defaultValue: 1 }) ?? 1,
  );
  const repoOffset = (repoPage - 1) * REPO_SELECTOR_PAGE_SIZE;

  const client = createApiIndexClient({
    apiToken: session.token,
    actor: session.actor,
  });

  try {
    const [tokensRes, reposRes] = await Promise.all([
      client.listTokens({
        includeRevoked: statusFilter !== "active",
        limit: TOKEN_PAGE_SIZE,
        offset,
      }),
      client
        .listRepos({
          q: repoQuery || undefined,
          limit: REPO_SELECTOR_PAGE_SIZE,
          offset: repoOffset,
        })
        .catch(() => ({
          items: [] as AdminRepoItem[],
          total: 0,
          limit: REPO_SELECTOR_PAGE_SIZE,
          offset: repoOffset,
        })),
    ]);

    return {
      tokens: tokensRes.items,
      total: tokensRes.total,
      page,
      pageSize: TOKEN_PAGE_SIZE,
      statusFilter,
      repos: reposRes.items,
      reposTotal: reposRes.total,
      repoPage,
      repoPageSize: REPO_SELECTOR_PAGE_SIZE,
      repoQuery,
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
  assertSameOriginMutation(request);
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
          { status: 400, headers: NO_STORE_HEADERS },
        );
      }

      const roleRaw = String(formData.get("role") ?? "read").trim();
      if (roleRaw !== "read" && roleRaw !== "admin") {
        return Response.json(
          { error: "role must be 'read' or 'admin'." },
          { status: 400, headers: NO_STORE_HEADERS },
        );
      }
      const role: ApiTokenRole = roleRaw;

      const scopeRaw = String(formData.get("scope_mode") ?? "all_repos").trim();
      if (scopeRaw !== "all_repos" && scopeRaw !== "selected_repos") {
        return Response.json(
          { error: "scope_mode must be 'all_repos' or 'selected_repos'." },
          { status: 400, headers: NO_STORE_HEADERS },
        );
      }
      const scopeMode: ApiTokenScopeMode = scopeRaw;

      if (role === "admin" && scopeMode === "selected_repos") {
        return Response.json(
          { error: "Admin tokens must use 'all_repos' scope." },
          { status: 400, headers: NO_STORE_HEADERS },
        );
      }

      const repoIds: number[] = [];
      if (scopeMode === "selected_repos") {
        const rawIds = formData.getAll("repo_ids");
        for (const rawId of rawIds) {
          const parsed = parseIntStrict(rawId, { min: 1 });
          if (parsed === null) {
            return Response.json(
              { error: "Invalid repository ID selected." },
              { status: 400, headers: NO_STORE_HEADERS },
            );
          }
          if (!repoIds.includes(parsed)) {
            repoIds.push(parsed);
          }
        }
        if (repoIds.length === 0) {
          return Response.json(
            { error: "Select at least one repository when using 'selected_repos' scope." },
            { status: 400, headers: NO_STORE_HEADERS },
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
            { status: 400, headers: NO_STORE_HEADERS },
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
            { status: 400, headers: NO_STORE_HEADERS },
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

      return Response.json(
        {
          ok: true,
          message: `Created ${role} API token '${created.token.name}'. Copy the plaintext secret below now — it will never be shown again.`,
          createdToken: created,
        } satisfies TokensActionResult,
        { status: 200, headers: NO_STORE_HEADERS },
      );
    }

    if (intent === "revoke_token") {
      const tokenId = parseIntStrict(formData.get("token_id"), { min: 1 });
      if (tokenId === null) {
        return Response.json(
          { error: "token_id must be a positive integer." },
          { status: 400, headers: NO_STORE_HEADERS },
        );
      }
      await client.revokeToken(tokenId);
      return Response.json(
        {
          ok: true,
          message: `Revoked API token #${tokenId}.`,
        } satisfies TokensActionResult,
        { status: 200, headers: NO_STORE_HEADERS },
      );
    }

    return Response.json(
      { error: `Unsupported action: ${intent}` },
      { status: 400, headers: NO_STORE_HEADERS },
    );
  } catch (err) {
    rethrowIfAuthError(err, request);
    const message = err instanceof ApiIndexError ? err.message : "Token operation failed.";
    return Response.json(
      { error: message },
      { status: err instanceof ApiIndexError ? err.status : 500, headers: NO_STORE_HEADERS },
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

function TokenRowRevokeButton({
  token,
  isRevoked,
  onFeedback,
}: {
  token: ApiTokenRecord;
  isRevoked: boolean;
  onFeedback: (kind: "success" | "danger", text: string) => void;
}) {
  const revokeFetcher = useFetcher<TokensActionResult>();
  const lastDataRef = useRef<TokensActionResult | undefined>(undefined);
  const busy = revokeFetcher.state !== "idle";

  useEffect(() => {
    if (
      revokeFetcher.state === "idle" &&
      revokeFetcher.data &&
      revokeFetcher.data !== lastDataRef.current
    ) {
      lastDataRef.current = revokeFetcher.data;
      if (revokeFetcher.data.error) {
        onFeedback("danger", revokeFetcher.data.error);
      } else if (revokeFetcher.data.message) {
        onFeedback("success", revokeFetcher.data.message);
      }
    }
  }, [revokeFetcher.state, revokeFetcher.data, onFeedback]);

  return (
    <ConfirmActionButton
      id={`revoke-token-${token.id}-btn`}
      triggerLabel={isRevoked ? "Revoked" : busy ? "Revoking…" : "Revoke"}
      triggerIcon={<Trash2 data-icon="inline-start" aria-hidden="true" />}
      variant="destructive"
      size="sm"
      disabled={isRevoked || busy}
      dialogTitle={`Revoke API token '${token.name}'?`}
      dialogDescription="Immediately invalidates this token for all snapshot, embedding, and admin requests. This cannot be undone."
      confirmLabel="Revoke Token"
      onConfirm={() => {
        const fd = new FormData();
        fd.set("intent", "revoke_token");
        fd.set("token_id", String(token.id));
        revokeFetcher.submit(fd, { method: "post", action: "/tokens" });
      }}
    />
  );
}

function CreateTokenSheet({
  initialRepos,
  initialReposTotal,
  repoPageSize,
  onCreated,
  onClose,
}: {
  initialRepos: AdminRepoItem[];
  initialReposTotal: number;
  repoPageSize: number;
  onCreated: (created: CreateTokenResult, message: string) => void;
  onClose: () => void;
}) {
  const fetcher = useFetcher<TokensActionResult>();
  const repoFetcher = useFetcher<Awaited<ReturnType<typeof loader>>>();
  const [role, setRole] = useState<ApiTokenRole>("read");
  const [scopeMode, setScopeMode] = useState<ApiTokenScopeMode>("all_repos");
  const [selectedRepoIds, setSelectedRepoIds] = useState<Set<number>>(new Set());
  const [repoSearch, setRepoSearch] = useState("");
  const [activeRepoQuery, setActiveRepoQuery] = useState("");
  const [activeRepoPage, setActiveRepoPage] = useState(1);
  const busy = fetcher.state !== "idle";

  const activeRepos = repoFetcher.data?.repos ?? initialRepos;
  const activeReposTotal = repoFetcher.data?.reposTotal ?? initialReposTotal;
  const effectivePageSize = repoFetcher.data?.repoPageSize ?? repoPageSize;
  const repoTotalPages = Math.max(1, Math.ceil(activeReposTotal / effectivePageSize));
  const isServerPaginated = activeReposTotal > activeRepos.length || activeRepoPage > 1 || Boolean(activeRepoQuery);
  const loadingRepos = repoFetcher.state === "loading";

  useEffect(() => {
    if (fetcher.state === "idle" && fetcher.data?.ok && fetcher.data.createdToken) {
      onCreated(
        fetcher.data.createdToken,
        fetcher.data.message ?? "API token created.",
      );
      onClose();
    }
  }, [fetcher.state, fetcher.data, onCreated, onClose]);

  const loadRepoPage = (query: string, nextPage: number) => {
    const qs = new URLSearchParams();
    if (query.trim()) qs.set("repo_q", query.trim());
    if (nextPage > 1) qs.set("repo_page", String(nextPage));
    setActiveRepoQuery(query.trim());
    setActiveRepoPage(nextPage);
    repoFetcher.load(`/tokens${qs.toString() ? `?${qs.toString()}` : ""}`);
  };

  const filteredRepos = useMemo(() => {
    const q = repoSearch.trim().toLowerCase();
    if (!q || isServerPaginated) return activeRepos;
    return activeRepos.filter(
      (r) => r.slug.toLowerCase().includes(q) || String(r.id) === q,
    );
  }, [activeRepos, repoSearch, isServerPaginated]);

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
                    <FieldLabel htmlFor="token-repo-search" className="sr-only">
                      Filter repositories by slug
                    </FieldLabel>
                    <Input
                      id="token-repo-search"
                      type="search"
                      aria-label="Filter repositories by slug"
                      className="h-8 flex-1 font-mono text-xs"
                      placeholder="Filter repositories by slug…"
                      value={repoSearch}
                      onChange={(e) => {
                        const val = e.target.value;
                        setRepoSearch(val);
                        if (val === "" && activeRepoQuery !== "") {
                          loadRepoPage("", 1);
                        }
                      }}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" && isServerPaginated) {
                          e.preventDefault();
                          loadRepoPage(repoSearch, 1);
                        }
                      }}
                    />
                    {isServerPaginated && (
                      <Button
                        id="token-repo-search-btn"
                        type="button"
                        variant="outline"
                        size="sm"
                        disabled={loadingRepos}
                        onClick={() => loadRepoPage(repoSearch, 1)}
                      >
                        <Search data-icon="inline-start" aria-hidden="true" />
                        Search
                      </Button>
                    )}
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
                      {isServerPaginated ? "Select Page" : "Select All"}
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
                  <div
                    className="max-h-48 overflow-y-auto overscroll-contain rounded-sm border border-border bg-secondary p-2"
                    aria-busy={loadingRepos}
                  >
                    {filteredRepos.length === 0 ? (
                      <p className="m-0 py-2 text-center text-xs text-muted-foreground">
                        {loadingRepos ? "Searching repositories…" : "No repositories available."}
                      </p>
                    ) : (
                      <div className="flex flex-col gap-1">
                        {filteredRepos.map((repo) => (
                          <label
                            key={repo.id}
                            className="flex min-h-6 cursor-pointer items-center justify-between gap-2 rounded-sm px-2 py-1 text-xs hover:bg-accent"
                          >
                            <span className="flex min-w-0 items-center gap-2">
                              <input
                                type="checkbox"
                                checked={selectedRepoIds.has(repo.id)}
                                onChange={() => toggleRepo(repo.id)}
                                className="size-4 accent-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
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
                  {isServerPaginated && (
                    <div className="flex flex-wrap items-center justify-between gap-2 text-[11.5px] text-muted-foreground">
                      <span className="mono">
                        Page {activeRepoPage} of {repoTotalPages} ({formatNumber(activeReposTotal)}{" "}
                        repos)
                      </span>
                      <div className="flex items-center gap-1.5">
                        <Button
                          type="button"
                          variant="outline"
                          size="sm"
                          disabled={loadingRepos || activeRepoPage <= 1}
                          onClick={() => loadRepoPage(activeRepoQuery, activeRepoPage - 1)}
                        >
                          Prev
                        </Button>
                        <Button
                          type="button"
                          variant="outline"
                          size="sm"
                          disabled={loadingRepos || activeRepoPage >= repoTotalPages}
                          onClick={() => loadRepoPage(activeRepoQuery, activeRepoPage + 1)}
                        >
                          Next
                        </Button>
                      </div>
                    </div>
                  )}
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
                <KeyRound data-icon="inline-start" aria-hidden="true" />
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
  const {
    tokens,
    total = tokens.length,
    page = 1,
    pageSize = TOKEN_PAGE_SIZE,
    statusFilter = "all",
    repos,
    reposTotal = repos.length,
    repoPageSize = REPO_SELECTOR_PAGE_SIZE,
    serverNowMs,
  } = loaderData;
  const [, setSearchParams] = useSearchParams();
  const [createOpen, setCreateOpen] = useState(false);
  const [revealedToken, setRevealedToken] = useState<CreateTokenResult | null>(null);
  const [banner, setBanner] = useState<{ kind: "success" | "danger"; text: string } | null>(null);
  const tokensHeadingId = useId();

  const handleRowFeedback = useCallback((kind: "success" | "danger", text: string) => {
    setBanner({ kind, text });
  }, []);

  const repoSlugMap = useMemo(() => {
    const map = new Map<number, string>();
    for (const r of repos) map.set(r.id, r.slug);
    return map;
  }, [repos]);

  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const isOutOfRangePage = page > totalPages && page > 1;

  const setStatusFilter = (nextStatus: TokenStatusFilter) => {
    const next = new URLSearchParams();
    if (nextStatus === "active") next.set("status", "active");
    setSearchParams(next);
  };

  const goToPage = (nextPage: number) => {
    const next = new URLSearchParams();
    if (statusFilter === "active") next.set("status", "active");
    if (nextPage > 1) next.set("page", String(nextPage));
    setSearchParams(next);
  };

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
          <Plus data-icon="inline-start" aria-hidden="true" />
          Create API Token
        </Button>
      </div>

      {banner && (
        <Alert
          id="tokens-feedback"
          variant={banner.kind}
          role={banner.kind === "danger" ? "alert" : "status"}
        >
          {banner.kind === "success" ? (
            <CheckCircle2 aria-hidden="true" />
          ) : (
            <AlertTriangle aria-hidden="true" />
          )}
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
              <ShieldAlert aria-hidden="true" />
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
              <AlertTriangle aria-hidden="true" />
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

      {/* Status Filter Pills */}
      <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="Filter tokens by status">
        <Button
          id="tokens-filter-all"
          type="button"
          size="sm"
          aria-pressed={statusFilter === "all"}
          variant={statusFilter === "all" ? "default" : "outline"}
          onClick={() => setStatusFilter("all")}
        >
          All Tokens
        </Button>
        <Button
          id="tokens-filter-active"
          type="button"
          size="sm"
          aria-pressed={statusFilter === "active"}
          variant={statusFilter === "active" ? "default" : "outline"}
          onClick={() => setStatusFilter("active")}
        >
          Active Only
        </Button>
      </div>

      <Card>
        <CardHeader>
          <CardTitle id={tokensHeadingId}>
            <KeyRound aria-hidden="true" />
            Managed API Tokens ({formatNumber(total)})
          </CardTitle>
          <CardAction>
            <Badge variant="success">
              <Shield aria-hidden="true" />
              SHA-256 hashed at rest
            </Badge>
          </CardAction>
        </CardHeader>

        <TableContainer tabIndex={0} role="region" aria-labelledby={tokensHeadingId}>
          {tokens.length === 0 ? (
            <Empty>
              <EmptyDescription>
                {isOutOfRangePage
                  ? total > 0
                    ? `Page ${page} is out of range (${formatNumber(total)} total across ${totalPages} ${totalPages === 1 ? "page" : "pages"}).`
                    : `Page ${page} is empty.`
                  : statusFilter === "active"
                    ? "No active API tokens match this filter."
                    : "No DB-managed API tokens created yet. Click Create API Token to provision a scoped read or admin token."}
              </EmptyDescription>
              {isOutOfRangePage && (
                <div className="mt-3 flex flex-wrap items-center justify-center gap-2">
                  <Button type="button" variant="outline" size="sm" onClick={() => goToPage(1)}>
                    Back to page 1
                  </Button>
                  {totalPages > 1 && (
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      onClick={() => goToPage(totalPages)}
                    >
                      Go to page {totalPages}
                    </Button>
                  )}
                </div>
              )}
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
                            {tok.repo_ids.slice(0, 2).map((rid) => (
                              <span
                                key={rid}
                                className="mono text-[11px] text-muted-foreground"
                              >
                                {repoSlugMap.get(rid) ?? `#${rid}`}
                              </span>
                            ))}
                            {tok.repo_ids.length > 2 && (
                              <span className="mono text-[11px] text-muted-foreground">
                                +{tok.repo_ids.length - 2} more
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
                        <TokenRowRevokeButton
                          token={tok}
                          isRevoked={isRevoked}
                          onFeedback={handleRowFeedback}
                        />
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          )}
        </TableContainer>

        {(totalPages > 1 || page > 1) && (
          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border px-4 py-2.5 text-xs text-muted-foreground">
            <span className="mono">
              Page {page} of {totalPages} ({formatNumber(total)} total)
            </span>
            <div className="flex items-center gap-1.5">
              {isOutOfRangePage && (
                <Button type="button" variant="outline" size="sm" onClick={() => goToPage(1)}>
                  Back to page 1
                </Button>
              )}
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={page <= 1}
                onClick={() => goToPage(Math.max(1, Math.min(page - 1, totalPages)))}
              >
                Previous
              </Button>
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={page >= totalPages}
                onClick={() => goToPage(page + 1)}
              >
                Next
              </Button>
            </div>
          </div>
        )}
      </Card>

      {createOpen && (
        <CreateTokenSheet
          initialRepos={repos}
          initialReposTotal={reposTotal}
          repoPageSize={repoPageSize}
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
