export const MIN_SESSION_SECRET_LENGTH = 32;

export interface ParseIntOptions {
  min?: number;
  max?: number;
  defaultValue?: number;
}

const REPO_SLUG_SEGMENT_RE = /^[a-z0-9._][a-z0-9._-]{0,127}$/;
const ENV_VAR_NAME_RE = /^[A-Z][A-Z0-9_]{0,127}$/;

/**
 * Built-in secret environment variable denylist mirroring Blueprint v2 (factory_core.security.guards).
 * Prevents exfiltration of control-plane credentials via repo token_env / webhook_secret_env.
 */
const DENIED_SECRET_ENV_EXACT = new Set([
  "DATABASE_URL",
  "ADMIN_API_TOKEN",
  "EMBED_INTERNAL_TOKEN",
  "EMBED_UPSTREAM_API_KEY",
  "CONSOLE_SESSION_SECRET",
  "PORTAL_SIGNING_SECRET",
  "PATH",
  "HOME",
  "TMPDIR",
  "LANG",
  "TERM",
  "USER",
  "SHELL",
  "PWD",
]);

const DENIED_SECRET_ENV_PREFIXES = [
  "LD_",
  "PYTHON",
  "UV_",
  "S3_",
  "RUSTFS_",
  "POSTGRES_",
  "PG",
  "EIDOS_",
  "EMBED_",
  "INDEXER_",
  "PORTAL_",
  "KUBERNETES_",
  "AWS_",
  "GOOGLE_",
  "AZURE_",
  "HTTP_PROXY",
  "HTTPS_PROXY",
  "NO_PROXY",
  "ALL_PROXY",
  "API_INDEX_",
  "CONSOLE_",
  "ADMIN_",
] as const;

/**
 * Strictly parse an integer from form/query/JSON input.
 * - Returns `defaultValue` only when the input is missing (`null`/`undefined`) or blank string.
 * - Returns `null` when non-blank input is not a finite integer or violates `[min, max]`.
 */
export function parseIntStrict(
  raw: unknown,
  { min, max, defaultValue }: ParseIntOptions = {},
): number | null {
  if (raw === null || raw === undefined) {
    return defaultValue ?? null;
  }
  let parsed: number;
  if (typeof raw === "number") {
    parsed = raw;
  } else {
    const trimmed = String(raw).trim();
    if (!trimmed) {
      return defaultValue ?? null;
    }
    if (!/^-?\d+$/.test(trimmed)) {
      return null;
    }
    parsed = Number(trimmed);
  }
  if (!Number.isSafeInteger(parsed)) {
    return null;
  }
  if (min !== undefined && parsed < min) {
    return null;
  }
  if (max !== undefined && parsed > max) {
    return null;
  }
  return parsed;
}

/**
 * Open-redirect guard for post-login navigation.
 * Re-checks `//` AFTER `new URL(...)` normalization so payloads like `/.//evil.example`
 * or `/%2e//evil.example` cannot normalize to protocol-relative URLs.
 */
export function safeNextPath(raw: string | null | undefined): string {
  if (!raw || !raw.startsWith("/") || raw.startsWith("//")) {
    return "/";
  }
  if (raw.includes("\\") || /[\x00-\x1f\x7f]/.test(raw)) {
    return "/";
  }
  try {
    const parsed = new URL(raw, "http://console.invalid");
    if (parsed.origin !== "http://console.invalid") {
      return "/";
    }
    if (!parsed.pathname.startsWith("/") || parsed.pathname.startsWith("//")) {
      return "/";
    }
    const lowerPath = parsed.pathname.toLowerCase();
    if (lowerPath.startsWith("/login") || lowerPath.startsWith("/logout")) {
      return "/";
    }
    return `${parsed.pathname}${parsed.search}${parsed.hash}`;
  } catch {
    return "/";
  }
}

export function validateRepoSlug(raw: string): { ok: true; value: string } | { ok: false; error: string } {
  const normalized = raw.trim().replace(/^\/+|\/+$/g, "").toLowerCase();
  if (!normalized || normalized.length > 200) {
    return { ok: false, error: "Repository slug is required (max 200 characters)." };
  }
  if (
    normalized.includes("://") ||
    normalized.includes("\\") ||
    normalized.includes("..") ||
    /[\s\x00-\x1f\x7f]/.test(normalized)
  ) {
    return { ok: false, error: "Repository slug must use 'owner/name' format without schemes, whitespace, or '..'." };
  }
  const parts = normalized.split("/");
  if (parts.length < 2) {
    return { ok: false, error: "Repository slug must use 'owner/name' format." };
  }
  for (const part of parts) {
    if (!part || part === "." || part === ".." || part.endsWith(".git") || !REPO_SLUG_SEGMENT_RE.test(part)) {
      return {
        ok: false,
        error: `Invalid slug segment '${part}'. Use lowercase letters, numbers, '.', '_', or '-' (cannot be '.', '..', start with '-', or end with '.git').`,
      };
    }
  }
  return { ok: true, value: normalized };
}

function hasDisallowedBranchSegments(value: string): boolean {
  const segments = value.split("/");
  for (const seg of segments) {
    if (!seg || seg.startsWith(".") || seg.endsWith(".lock")) {
      return true;
    }
  }
  return false;
}

const CONTROL_CHARS_RE = /[\x00-\x1f\x7f]/;

export function hasControlChars(raw: string): boolean {
  return CONTROL_CHARS_RE.test(raw);
}

export function stripAsciiSpaces(raw: string): string {
  return raw.replace(/^ +| +$/g, "");
}

export function validateBranchName(raw: string): { ok: true; value: string } | { ok: false; error: string } {
  if (hasControlChars(raw)) {
    return { ok: false, error: "Branch name contains disallowed Git ref characters." };
  }
  const trimmed = stripAsciiSpaces(raw) || "main";
  if (trimmed.length > 255) {
    return { ok: false, error: "Branch name must be 255 characters or fewer." };
  }
  if (
    /[^\x21-\x7e]/.test(trimmed) ||
    trimmed.startsWith("-") ||
    trimmed.startsWith("/") ||
    trimmed.startsWith(".") ||
    trimmed.endsWith("/") ||
    trimmed.endsWith(".") ||
    trimmed.endsWith(".lock") ||
    trimmed.includes("..") ||
    trimmed.includes("@{") ||
    trimmed.includes("//") ||
    /[~^:?*[\]\\]/.test(trimmed) ||
    hasDisallowedBranchSegments(trimmed)
  ) {
    return { ok: false, error: "Branch name contains disallowed Git ref characters." };
  }
  return { ok: true, value: trimmed };
}

const SNAPSHOT_SHA_RE = /^(?:latest|[0-9a-f]{7,64})$/i;

export function validateSnapshotSha(
  raw: string | null | undefined,
): { ok: true; value: string | null } | { ok: false; error: string } {
  if (raw === null || raw === undefined) {
    return { ok: true, value: null };
  }
  if (hasControlChars(raw)) {
    return {
      ok: false,
      error: "Invalid 'sha' parameter; expected 'latest' or a 7..64 character hexadecimal commit SHA.",
    };
  }
  const trimmed = stripAsciiSpaces(raw);
  if (!trimmed) {
    return { ok: true, value: null };
  }
  if (!SNAPSHOT_SHA_RE.test(trimmed)) {
    return {
      ok: false,
      error: "Invalid 'sha' parameter; expected 'latest' or a 7..64 character hexadecimal commit SHA.",
    };
  }
  return { ok: true, value: trimmed.toLowerCase() };
}

export const MAX_TRACKED_BRANCHES = 50;

export function validateBranchPattern(
  raw: string,
): { ok: true; value: string } | { ok: false; error: string } {
  const trimmed = raw.trim();
  if (!trimmed || trimmed.length > 255) {
    return { ok: false, error: "Branch pattern must be between 1 and 255 characters." };
  }
  if (
    /[^\x21-\x7e]/.test(trimmed) ||
    trimmed.startsWith("-") ||
    trimmed.startsWith("/") ||
    trimmed.startsWith(".") ||
    trimmed.endsWith("/") ||
    trimmed.endsWith(".") ||
    trimmed.endsWith(".lock") ||
    trimmed.includes("..") ||
    trimmed.includes("@{") ||
    trimmed.includes("//") ||
    trimmed.includes("***") ||
    /[~^:[\]\\]/.test(trimmed) ||
    hasDisallowedBranchSegments(trimmed)
  ) {
    return { ok: false, error: `Invalid Git branch pattern '${trimmed}'.` };
  }
  return { ok: true, value: trimmed };
}

export function parseTrackedBranchesInput(
  raw: string | null | undefined,
  defaultBranch: string,
): { ok: true; value: string[] } | { ok: false; error: string } {
  const trimmed = (raw ?? "").trim();
  if (!trimmed) {
    return { ok: true, value: [defaultBranch || "main"] };
  }
  const parts = trimmed
    .split(/[,\n]+/)
    .map((part) => part.trim())
    .filter(Boolean);
  const deduped: string[] = [];
  const seen = new Set<string>();
  for (const part of parts) {
    const res = validateBranchPattern(part);
    if (!res.ok) {
      return res;
    }
    if (!seen.has(res.value)) {
      seen.add(res.value);
      deduped.push(res.value);
    }
  }
  if (deduped.length === 0) {
    return { ok: true, value: [defaultBranch || "main"] };
  }
  if (deduped.length > MAX_TRACKED_BRANCHES) {
    return {
      ok: false,
      error: `tracked_branches supports at most ${MAX_TRACKED_BRANCHES} patterns per repository.`,
    };
  }
  return { ok: true, value: deduped };
}

const BLOCKED_METADATA_HOSTS = new Set([
  "metadata",
  "metadata.google.internal",
  "metadata.goog",
  "metadata.azure.com",
  "metadata.ec2.internal",
  "instance-data",
  "instance-data.ec2.internal",
  "169.254.169.254",
  "100.100.100.200",
  "168.63.129.16",
]);

const INTERNAL_HOST_SUFFIXES = [".svc", ".svc.cluster.local", ".internal", ".local"] as const;

function isBlockedMetadataHost(hostname: string): boolean {
  const normalized = hostname.toLowerCase().replace(/^\[|\]$/g, "").replace(/\.+$/, "");
  if (BLOCKED_METADATA_HOSTS.has(normalized)) return true;
  if (normalized === "255.255.255.255") return true;
  for (const suffix of [
    ".metadata.google.internal",
    ".metadata.goog",
    ".metadata.azure.com",
    ".metadata.ec2.internal",
    ".instance-data",
    ".instance-data.ec2.internal",
  ]) {
    if (normalized.endsWith(suffix)) return true;
  }
  if (normalized.startsWith("fd00:ec2:")) return true;
  return false;
}

function isPrivateOrLocalCloneHost(hostname: string): boolean {
  const normalized = hostname.toLowerCase().replace(/^\[|\]$/g, "").replace(/\.+$/, "");
  if (!normalized) return false;
  if (normalized === "localhost" || normalized.endsWith(".localhost")) return true;
  if (normalized === "::1" || normalized === "0:0:0:0:0:0:0:1") return true;
  if (INTERNAL_HOST_SUFFIXES.some((suffix) => normalized.endsWith(suffix))) return true;
  if (!normalized.includes(".") && !normalized.includes(":")) return true;

  const ipv4Match = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(normalized);
  if (ipv4Match) {
    const octets = ipv4Match.slice(1).map(Number);
    if (octets.some((n) => n < 0 || n > 255)) return false;
    const [a, b] = octets as [number, number, number, number];
    if (a === 127 || a === 10) return true;
    if (a === 192 && b === 168) return true;
    if (a === 172 && b >= 16 && b <= 31) return true;
    return false;
  }

  // RFC 4193 IPv6 Unique Local Address (fc00::/7), excluding IMDSv2 fd00:ec2::/64
  if (/^f[cd][0-9a-f]{2}:/.test(normalized) && !normalized.startsWith("fd00:ec2:")) {
    return true;
  }
  return false;
}

/**
 * Validates that a repository clone URL is a clean HTTPS URL (or HTTP strictly for
 * private, loopback, or cluster-internal hosts when allowlisted on `api-index`) with
 * zero embedded credentials, query strings, fragments, or blocked cloud metadata hosts.
 * Rejects file://, ssh://, git://, public http://, and local filesystem paths.
 */
export function validateHttpsCloneUrl(
  raw: string | null | undefined,
  opts: { required?: boolean } = {},
): { ok: true; value: string | null } | { ok: false; error: string } {
  const trimmed = (raw ?? "").trim();
  if (!trimmed) {
    if (opts.required) {
      return { ok: false, error: "Clone URL (HTTPS) is required for bare_git repositories." };
    }
    return { ok: true, value: null };
  }
  if (/[\s\x00-\x1f\x7f\\]/.test(trimmed)) {
    return {
      ok: false,
      error: "Clone URL must not contain whitespace, control characters, or backslashes.",
    };
  }
  if (trimmed.includes("?") || trimmed.includes("#")) {
    return { ok: false, error: "Clone URL must not contain query parameters or fragments." };
  }
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return { ok: false, error: "Clone URL must be a valid https:// (or private http://) URL." };
  }
  if (parsed.protocol !== "https:" && parsed.protocol !== "http:") {
    return { ok: false, error: "Clone URL must use https:// (ssh://, git://, and file:// are rejected)." };
  }
  if (parsed.username || parsed.password) {
    return {
      ok: false,
      error: "Clone URL must not embed credentials. Reference a Git token via token_env instead.",
    };
  }
  if (!parsed.hostname) {
    return { ok: false, error: "Clone URL must include a valid hostname." };
  }
  if (isBlockedMetadataHost(parsed.hostname)) {
    return { ok: false, error: `Clone URL host '${parsed.hostname}' is a blocked cloud metadata endpoint.` };
  }
  if (parsed.protocol === "http:" && !isPrivateOrLocalCloneHost(parsed.hostname)) {
    return {
      ok: false,
      error:
        "Clone URL must use https:// for public hosts (plain http:// is only allowed for private, loopback, or cluster-internal hosts when enabled on api-index).",
    };
  }
  return { ok: true, value: trimmed };
}

export function validatePublicApiUrl(
  raw: string | null | undefined,
): { ok: true; value: string | null } | { ok: false; error: string } {
  const trimmed = (raw ?? "").trim();
  if (!trimmed) {
    return { ok: true, value: null };
  }
  if (/[\s\x00-\x1f\x7f]/.test(trimmed)) {
    return { ok: false, error: "Public API URL must not contain whitespace or control characters." };
  }
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return { ok: false, error: "Public API URL must be a valid http:// or https:// URL." };
  }
  if (parsed.protocol !== "https:" && parsed.protocol !== "http:") {
    return { ok: false, error: "Public API URL must use https:// or http://." };
  }
  if (parsed.username || parsed.password) {
    return { ok: false, error: "Public API URL must not embed username or password credentials." };
  }
  return { ok: true, value: trimmed.replace(/\/+$/, "") };
}

const PEM_MARKERS = [
  "-----begin",
  "-----end",
  "private key",
  "rsa private",
  "ec private",
  "openssh private",
  "proc-type:",
  "dek-info:",
] as const;

/**
 * Returns true if value appears to contain raw PEM headers or private key material.
 */
export function containsPemMaterial(raw: string): boolean {
  const lowered = raw.toLowerCase();
  return PEM_MARKERS.some((marker) => lowered.includes(marker));
}

/**
 * Validates that a credential reference is an uppercase environment variable name (never a raw secret)
 * and is not on the control-plane secret denylist.
 */
export function validateEnvVarRef(
  raw: string | null | undefined,
  label: string,
): { ok: true; value: string | null } | { ok: false; error: string } {
  const trimmed = (raw ?? "").trim();
  if (!trimmed) {
    return { ok: true, value: null };
  }
  if (containsPemMaterial(trimmed)) {
    return {
      ok: false,
      error: `${label} must not contain raw private key or PEM material.`,
    };
  }
  if (!ENV_VAR_NAME_RE.test(trimmed)) {
    return {
      ok: false,
      error: `${label} must be an uppercase environment variable name (e.g. GITHUB_TOKEN), never a raw secret value.`,
    };
  }
  if (
    DENIED_SECRET_ENV_EXACT.has(trimmed) ||
    DENIED_SECRET_ENV_PREFIXES.some((prefix) => trimmed.startsWith(prefix))
  ) {
    return {
      ok: false,
      error: `${label} '${trimmed}' is reserved by the control plane and cannot be referenced by repositories.`,
    };
  }
  return { ok: true, value: trimmed };
}

const GITHUB_ORG_RE = /^[a-z0-9](?:[a-z0-9-]{0,37}[a-z0-9])?$/;
const GITLAB_GROUP_SEGMENT_RE = /^[a-z0-9_][a-z0-9._-]{0,127}$/;
const TOPIC_RE = /^[a-z0-9][a-z0-9._-]{0,63}$/;

export function validateOrgOrGroup(
  forge: "github" | "gitlab",
  raw: string,
): { ok: true; value: string } | { ok: false; error: string } {
  const cleaned = raw.trim().replace(/^\/+|\/+$/g, "").toLowerCase();
  if (!cleaned) {
    return {
      ok: false,
      error: forge === "github" ? "GitHub organization name is required." : "GitLab group path is required.",
    };
  }
  if (cleaned.includes("..") || cleaned.includes("\\") || /[\s\x00-\x1f\x7f]/.test(cleaned)) {
    return { ok: false, error: "Organization/group contains disallowed characters." };
  }
  if (forge === "github") {
    if (cleaned.includes("/") || !GITHUB_ORG_RE.test(cleaned)) {
      return {
        ok: false,
        error: "GitHub organization must be a single 1..39 character login (letters, digits, hyphens).",
      };
    }
    return { ok: true, value: cleaned };
  }
  for (const seg of cleaned.split("/")) {
    if (!seg || seg === "." || seg === ".." || seg.endsWith(".git") || !GITLAB_GROUP_SEGMENT_RE.test(seg)) {
      return { ok: false, error: `Invalid GitLab group segment '${seg}'.` };
    }
  }
  return { ok: true, value: cleaned };
}

export function parseTopicFilterInput(
  raw: string | null | undefined,
): { ok: true; value: string[] } | { ok: false; error: string } {
  const trimmed = (raw ?? "").trim();
  if (!trimmed) {
    return { ok: true, value: [] };
  }
  const seen = new Set<string>();
  const topics: string[] = [];
  for (const part of trimmed.split(",")) {
    const t = part.trim().toLowerCase();
    if (!t) continue;
    if (!TOPIC_RE.test(t)) {
      return {
        ok: false,
        error: `Invalid topic '${t}'. Use lowercase letters, digits, '.', '_', or '-'.`,
      };
    }
    if (!seen.has(t)) {
      seen.add(t);
      topics.push(t);
    }
  }
  if (topics.length > 32) {
    return { ok: false, error: "At most 32 topic filters are supported." };
  }
  return { ok: true, value: topics };
}

export function validateDiscoveryApiBaseUrl(
  raw: string | null | undefined,
): { ok: true; value: string | null } | { ok: false; error: string } {
  const trimmed = (raw ?? "").trim();
  if (!trimmed) {
    return { ok: true, value: null };
  }
  if (/[\s\x00-\x1f\x7f\\]/.test(trimmed)) {
    return { ok: false, error: "API base URL must not contain whitespace, control characters, or backslashes." };
  }
  if (trimmed.includes("?") || trimmed.includes("#")) {
    return { ok: false, error: "API base URL must not contain query parameters or fragments." };
  }
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return { ok: false, error: "API base URL must be a valid https:// or http:// URL." };
  }
  if (parsed.protocol !== "https:" && parsed.protocol !== "http:") {
    return { ok: false, error: "API base URL must use https:// or http://." };
  }
  if (parsed.username || parsed.password) {
    return { ok: false, error: "API base URL must not embed credentials. Reference a token via token_env instead." };
  }
  if (!parsed.hostname) {
    return { ok: false, error: "API base URL must include a valid hostname." };
  }
  return { ok: true, value: trimmed.replace(/\/+$/, "") };
}

export function validateDiscoveryRegex(
  raw: string | null | undefined,
  label: string,
): { ok: true; value: string | null } | { ok: false; error: string } {
  const trimmed = (raw ?? "").trim();
  if (!trimmed) {
    return { ok: true, value: null };
  }
  if (trimmed.length > 256) {
    return { ok: false, error: `${label} must be 256 characters or fewer.` };
  }
  if (/[\x00-\x1f\x7f]/.test(trimmed)) {
    return { ok: false, error: `${label} must not contain control characters.` };
  }
  try {
    const jsCompat = trimmed.replace(/\(\?P</g, "(?<");
    new RegExp(jsCompat, "i");
  } catch {
    return { ok: false, error: `${label} is not a valid regular expression.` };
  }
  return { ok: true, value: trimmed };
}

/**
 * Validates a mounted GitHub App private key file path reference against raw PEM material,
 * relative paths, traversal segments, URLs, and control characters.
 */
export function validateSecretFileRef(
  raw: string | null | undefined,
  label: string,
): { ok: true; value: string | null } | { ok: false; error: string } {
  if (raw === null || raw === undefined) {
    return { ok: true, value: null };
  }
  const trimmed = raw.trim();
  if (!trimmed) {
    return { ok: true, value: null };
  }
  if (raw !== trimmed) {
    return { ok: false, error: `${label} must not have leading or trailing whitespace.` };
  }
  if (containsPemMaterial(trimmed)) {
    return { ok: false, error: `${label} must not contain raw private key or PEM material.` };
  }
  if (/[\s\x00-\x1f\x7f\\]/.test(trimmed)) {
    return { ok: false, error: `${label} must not contain whitespace, control characters, or backslashes.` };
  }
  if (trimmed.includes("://")) {
    return { ok: false, error: `${label} must be an absolute filesystem path, not a URL.` };
  }
  if (trimmed.startsWith("-") || !trimmed.startsWith("/")) {
    return { ok: false, error: `${label} must be an absolute path inside an allowed secrets directory.` };
  }
  if (trimmed.endsWith("/")) {
    return { ok: false, error: `${label} must reference a regular file, not a directory.` };
  }
  const segments = trimmed.split("/");
  if (segments.includes("..") || segments[segments.length - 1] === "" || segments[segments.length - 1] === ".") {
    return { ok: false, error: `${label} must not contain '..' traversal segments or end with '.'.` };
  }
  return { ok: true, value: trimmed };
}

const CREDENTIAL_NAME_RE = /^[A-Za-z0-9][A-Za-z0-9._ -]{0,119}$/;

/**
 * Validates a reusable forge credential profile name (1..120 chars, slug/label safe, no PEM material).
 */
export function validateCredentialName(
  raw: string | null | undefined,
): { ok: true; value: string } | { ok: false; error: string } {
  const trimmed = (raw ?? "").trim();
  if (!trimmed || trimmed.length > 120) {
    return { ok: false, error: "Credential profile name is required (1..120 characters)." };
  }
  if (containsPemMaterial(trimmed)) {
    return { ok: false, error: "Credential profile name must not contain raw private key or PEM material." };
  }
  if (!CREDENTIAL_NAME_RE.test(trimmed)) {
    return {
      ok: false,
      error: "Credential profile name must start with a letter or digit and contain only letters, digits, spaces, '.', '_', or '-'.",
    };
  }
  return { ok: true, value: trimmed };
}
