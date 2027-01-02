import type { BulkReposInput, RepoCreateInput, RepoForge } from "./types";
import {
  MAX_TRACKED_BRANCHES,
  parseIntStrict,
  validateBranchName,
  validateBranchPattern,
  validateEnvVarRef,
  validateHttpsCloneUrl,
  validateRepoSlug,
  validateSecretFileRef,
} from "./validation";

export const MAX_BULK_REPOS = 500;

export const SAMPLE_BULK_JSON = JSON.stringify(
  {
    trigger_rebuild: true,
    repos: [
      {
        slug: "acme/payments",
        forge: "github",
        default_branch: "main",
        tracked_branches: ["main", "release/*"],
        clone_url: "https://github.com/acme/payments.git",
        token_env: "GITHUB_TOKEN",
        webhook_secret_env: "GITHUB_WEBHOOK_SECRET",
        enabled: true,
        index_enabled: true,
      },
      {
        slug: "acme/billing",
        forge: "gitlab",
        default_branch: "main",
        clone_url: "https://gitlab.example.com/acme/billing.git",
        token_env: "GITLAB_TOKEN",
        webhook_secret_env: "GITLAB_WEBHOOK_TOKEN",
        history_depth: 250,
        max_snapshots: 5,
      },
    ],
  },
  null,
  2,
);

export const SAMPLE_BULK_YAML = [
  "trigger_rebuild: true",
  "repos:",
  "  - slug: acme/payments",
  "    forge: github",
  "    default_branch: main",
  '    tracked_branches: ["main", "release/*"]',
  "    clone_url: https://github.com/acme/payments.git",
  "    token_env: GITHUB_TOKEN",
  "    webhook_secret_env: GITHUB_WEBHOOK_SECRET",
  "    enabled: true",
  "    index_enabled: true",
  "  - slug: acme/billing",
  "    forge: gitlab",
  "    default_branch: main",
  "    clone_url: https://gitlab.example.com/acme/billing.git",
  "    token_env: GITLAB_TOKEN",
  "    webhook_secret_env: GITLAB_WEBHOOK_TOKEN",
  "    history_depth: 250",
  "    max_snapshots: 5",
].join("\n");

export type BulkParseResult =
  | { ok: true; payload: BulkReposInput; manifestTriggerRebuild?: boolean }
  | { ok: false; error: string };

function stripYamlInlineComment(raw: string): string {
  let inSingle = false;
  let inDouble = false;
  let escaped = false;
  for (let i = 0; i < raw.length; i += 1) {
    const ch = raw[i];
    if (inDouble) {
      if (escaped) {
        escaped = false;
      } else if (ch === "\\") {
        escaped = true;
      } else if (ch === '"') {
        inDouble = false;
      }
      continue;
    }
    if (inSingle) {
      if (ch === "'") {
        if (raw[i + 1] === "'") {
          i += 1;
        } else {
          inSingle = false;
        }
      }
      continue;
    }
    if (ch === '"') {
      inDouble = true;
    } else if (ch === "'") {
      inSingle = true;
    } else if (ch === "#" && (i === 0 || /\s/.test(raw[i - 1] ?? ""))) {
      return raw.slice(0, i).trimEnd();
    }
  }
  return raw.trimEnd();
}

function parseYamlScalar(rawValue: string): unknown {
  const value = rawValue.trim();
  if (!value || value === "null" || value === "Null" || value === "NULL" || value === "~") {
    return null;
  }
  if (value === "true" || value === "True" || value === "TRUE") {
    return true;
  }
  if (value === "false" || value === "False" || value === "FALSE") {
    return false;
  }
  if (value.startsWith("[") && value.endsWith("]") && value.length >= 2) {
    try {
      return JSON.parse(value);
    } catch {
      const inner = value.slice(1, -1).trim();
      if (!inner) return [];
      return inner.split(",").map((item) => parseYamlScalar(item));
    }
  }
  if (value.startsWith('"') && value.endsWith('"') && value.length >= 2) {
    try {
      return JSON.parse(value);
    } catch {
      return value.slice(1, -1);
    }
  }
  if (value.startsWith("'") && value.endsWith("'") && value.length >= 2) {
    return value.slice(1, -1).replaceAll("''", "'");
  }
  if (/^-?\d+$/.test(value)) {
    return Number(value);
  }
  return value;
}

function parseKeyValueLine(
  text: string,
  lineNo: number,
): { key: string; value: unknown; isEmptyValue: boolean } {
  const match = /^([A-Za-z_][A-Za-z0-9_-]*)\s*:(?:\s+(.*))?$/.exec(text);
  if (!match) {
    throw new Error(`Line ${lineNo}: expected 'key: value' mapping entry.`);
  }
  const key = match[1] ?? "";
  const rawVal = match[2] ?? "";
  return { key, value: parseYamlScalar(rawVal), isEmptyValue: rawVal.trim() === "" };
}

function parseYamlReposDocument(text: string): { repos: unknown[]; trigger_rebuild?: unknown } {
  const rawLines = text.replace(/\r\n/g, "\n").split("\n");
  const repos: Array<Record<string, unknown>> = [];
  let triggerRebuild: unknown;
  let current: Record<string, unknown> | null = null;
  let currentItemIndent = -1;
  let activeListKey: string | null = null;
  let activeListKeyIndent = -1;
  let seenReposKey = false;

  for (let idx = 0; idx < rawLines.length; idx += 1) {
    const lineNo = idx + 1;
    const stripped = stripYamlInlineComment(rawLines[idx] ?? "");
    const trimmed = stripped.trim();
    if (!trimmed || trimmed === "---" || trimmed === "...") {
      continue;
    }

    const indent = stripped.length - stripped.trimStart().length;

    if (indent === 0 && !trimmed.startsWith("-")) {
      activeListKey = null;
      activeListKeyIndent = -1;
      if (current) {
        repos.push(current);
        current = null;
        currentItemIndent = -1;
      }
      if (/^repos\s*:\s*$/.test(trimmed)) {
        seenReposKey = true;
        continue;
      }
      if (/^repos\s*:\s*\[.*\]$/.test(trimmed)) {
        seenReposKey = true;
        const jsonPart = trimmed.slice(trimmed.indexOf("["));
        const parsedInline = JSON.parse(jsonPart);
        if (!Array.isArray(parsedInline)) {
          throw new Error(`Line ${lineNo}: 'repos' must be a list.`);
        }
        return { repos: parsedInline, trigger_rebuild: triggerRebuild };
      }
      const kv = parseKeyValueLine(trimmed, lineNo);
      if (kv.key === "trigger_rebuild") {
        triggerRebuild = kv.value;
        continue;
      }
      throw new Error(`Line ${lineNo}: unsupported top-level YAML key '${kv.key}'. Expected 'repos:' or a '- slug:' list.`);
    }

    if (trimmed.startsWith("- ") || trimmed === "-") {
      if (
        current &&
        activeListKey !== null &&
        indent >= activeListKeyIndent &&
        indent > currentItemIndent
      ) {
        const itemRaw = trimmed.slice(1).trim();
        if (!itemRaw) {
          throw new Error(`Line ${lineNo}: expected a list value after '-' for '${activeListKey}'.`);
        }
        const existingVal = current[activeListKey];
        const targetList = Array.isArray(existingVal) ? existingVal : [];
        if (!Array.isArray(existingVal)) {
          current[activeListKey] = targetList;
        }
        targetList.push(parseYamlScalar(itemRaw));
        continue;
      }

      activeListKey = null;
      activeListKeyIndent = -1;
      if (current) {
        repos.push(current);
      }
      currentItemIndent = indent;
      const rest = trimmed.slice(1).trim();
      if (!rest) {
        current = {};
        continue;
      }
      if (rest.startsWith("{") && rest.endsWith("}")) {
        const parsedObj = JSON.parse(rest);
        if (!parsedObj || typeof parsedObj !== "object" || Array.isArray(parsedObj)) {
          throw new Error(`Line ${lineNo}: inline list item must be a JSON object.`);
        }
        current = parsedObj as Record<string, unknown>;
        continue;
      }
      const kv = parseKeyValueLine(rest, lineNo);
      current = { [kv.key]: kv.value };
      if (kv.isEmptyValue) {
        activeListKey = kv.key;
        activeListKeyIndent = indent + 2;
      }
      continue;
    }

    if (current && indent > currentItemIndent) {
      activeListKey = null;
      activeListKeyIndent = -1;
      const kv = parseKeyValueLine(trimmed, lineNo);
      current[kv.key] = kv.value;
      if (kv.isEmptyValue) {
        activeListKey = kv.key;
        activeListKeyIndent = indent;
      }
      continue;
    }

    if (seenReposKey && indent > 0) {
      throw new Error(`Line ${lineNo}: expected a YAML list item starting with '- '.`);
    }
    throw new Error(`Line ${lineNo}: unexpected YAML syntax near '${trimmed.slice(0, 40)}'.`);
  }

  if (current) {
    repos.push(current);
  }
  return { repos, trigger_rebuild: triggerRebuild };
}

function validateRepoEntry(entry: unknown, index: number): { ok: true; repo: RepoCreateInput } | { ok: false; error: string } {
  const prefix = `Repo #${index + 1}`;
  if (!entry || typeof entry !== "object" || Array.isArray(entry)) {
    return { ok: false, error: `${prefix}: each item must be an object.` };
  }
  const obj = entry as Record<string, unknown>;

  if (typeof obj.slug !== "string") {
    return { ok: false, error: `${prefix}: 'slug' is required and must be a string.` };
  }
  const slugRes = validateRepoSlug(obj.slug);
  if (!slugRes.ok) {
    return { ok: false, error: `${prefix}: ${slugRes.error}` };
  }

  const rawForge = obj.forge === undefined || obj.forge === null ? "github" : String(obj.forge).trim().toLowerCase();
  if (rawForge !== "github" && rawForge !== "gitlab" && rawForge !== "bare_git") {
    return { ok: false, error: `${prefix} (${slugRes.value}): forge must be github, gitlab, or bare_git.` };
  }
  const forge: RepoForge = rawForge;

  const branchRes = validateBranchName(
    obj.default_branch === undefined || obj.default_branch === null ? "main" : String(obj.default_branch),
  );
  if (!branchRes.ok) {
    return { ok: false, error: `${prefix} (${slugRes.value}): ${branchRes.error}` };
  }

  const cloneUrlRes = validateHttpsCloneUrl(
    obj.clone_url === undefined || obj.clone_url === null ? null : String(obj.clone_url),
    { required: forge === "bare_git" },
  );
  if (!cloneUrlRes.ok) {
    return { ok: false, error: `${prefix} (${slugRes.value}): ${cloneUrlRes.error}` };
  }

  const parseOptionalString = (
    val: unknown,
    field: string,
  ): { ok: true; value: string | null } | { ok: false; error: string } => {
    if (val === undefined || val === null) {
      return { ok: true, value: null };
    }
    if (typeof val !== "string") {
      return { ok: false, error: `${prefix} (${slugRes.value}): '${field}' must be a string.` };
    }
    return { ok: true, value: val };
  };

  const tokenRaw = parseOptionalString(obj.token_env, "token_env");
  if (!tokenRaw.ok) return tokenRaw;
  const tokenEnvRes = validateEnvVarRef(tokenRaw.value, "token_env");
  if (!tokenEnvRes.ok) {
    return { ok: false, error: `${prefix} (${slugRes.value}): ${tokenEnvRes.error}` };
  }

  const webhookRaw = parseOptionalString(obj.webhook_secret_env, "webhook_secret_env");
  if (!webhookRaw.ok) return webhookRaw;
  const webhookEnvRes = validateEnvVarRef(webhookRaw.value, "webhook_secret_env");
  if (!webhookEnvRes.ok) {
    return { ok: false, error: `${prefix} (${slugRes.value}): ${webhookEnvRes.error}` };
  }

  const parseBool = (val: unknown, fallback: boolean, field: string): boolean | string => {
    if (val === undefined || val === null) return fallback;
    if (typeof val === "boolean") return val;
    return `${prefix} (${slugRes.value}): '${field}' must be a boolean.`;
  };

  const enabled = parseBool(obj.enabled, true, "enabled");
  if (typeof enabled === "string") return { ok: false, error: enabled };
  const indexEnabled = parseBool(obj.index_enabled, true, "index_enabled");
  if (typeof indexEnabled === "string") return { ok: false, error: indexEnabled };

  let itemTriggerRebuild: boolean | undefined;
  if (obj.trigger_rebuild !== undefined && obj.trigger_rebuild !== null) {
    if (typeof obj.trigger_rebuild !== "boolean") {
      return {
        ok: false,
        error: `${prefix} (${slugRes.value}): 'trigger_rebuild' must be a boolean.`,
      };
    }
    itemTriggerRebuild = obj.trigger_rebuild;
  }

  let portalEnabled: boolean | null | undefined;
  if (obj.portal_enabled === undefined) {
    portalEnabled = undefined;
  } else if (obj.portal_enabled === null || obj.portal_enabled === "") {
    portalEnabled = null;
  } else if (typeof obj.portal_enabled === "boolean") {
    portalEnabled = obj.portal_enabled;
  } else {
    return {
      ok: false,
      error: `${prefix} (${slugRes.value}): 'portal_enabled' must be a boolean or null.`,
    };
  }

  const parseOptionalInt = (
    val: unknown,
    field: string,
    min: number,
    max: number,
  ): { ok: true; value: number | null } | { ok: false; error: string } => {
    if (val === undefined || val === null || val === "") {
      return { ok: true, value: null };
    }
    if (typeof val === "boolean") {
      return { ok: false, error: `${prefix} (${slugRes.value}): '${field}' must be an integer (${min}..${max}).` };
    }
    const parsed = parseIntStrict(val, { min, max });
    if (parsed === null) {
      return { ok: false, error: `${prefix} (${slugRes.value}): '${field}' must be an integer (${min}..${max}).` };
    }
    return { ok: true, value: parsed };
  };

  const credProfileRes = parseOptionalInt(
    obj.credential_profile_id,
    "credential_profile_id",
    1,
    Number.MAX_SAFE_INTEGER,
  );
  if (!credProfileRes.ok) return credProfileRes;

  const appIdRes = parseOptionalInt(obj.github_app_id, "github_app_id", 1, Number.MAX_SAFE_INTEGER);
  if (!appIdRes.ok) return appIdRes;
  const appInstIdRes = parseOptionalInt(
    obj.github_app_installation_id,
    "github_app_installation_id",
    1,
    Number.MAX_SAFE_INTEGER,
  );
  if (!appInstIdRes.ok) return appInstIdRes;

  const appKeyEnvRaw = parseOptionalString(obj.github_app_private_key_env, "github_app_private_key_env");
  if (!appKeyEnvRaw.ok) return appKeyEnvRaw;
  const appKeyEnvRes = validateEnvVarRef(appKeyEnvRaw.value, "github_app_private_key_env");
  if (!appKeyEnvRes.ok) {
    return { ok: false, error: `${prefix} (${slugRes.value}): ${appKeyEnvRes.error}` };
  }

  const appKeyFileRaw = parseOptionalString(obj.github_app_private_key_file, "github_app_private_key_file");
  if (!appKeyFileRaw.ok) return appKeyFileRaw;
  const appKeyFileRes = validateSecretFileRef(appKeyFileRaw.value, "github_app_private_key_file");
  if (!appKeyFileRes.ok) {
    return { ok: false, error: `${prefix} (${slugRes.value}): ${appKeyFileRes.error}` };
  }

  const hasGitHubApp =
    appIdRes.value !== null ||
    appInstIdRes.value !== null ||
    appKeyEnvRes.value !== null ||
    appKeyFileRes.value !== null;
  if (credProfileRes.value !== null) {
    if (forge === "bare_git") {
      return {
        ok: false,
        error: `${prefix} (${slugRes.value}): credential_profile_id is only supported for github or gitlab repositories.`,
      };
    }
    if (tokenEnvRes.value !== null || hasGitHubApp) {
      return {
        ok: false,
        error: `${prefix} (${slugRes.value}): configure either 'credential_profile_id' or inline credentials ('token_env' / 'github_app_*'), not both.`,
      };
    }
  }
  if (hasGitHubApp) {
    if (forge !== "github") {
      return {
        ok: false,
        error: `${prefix} (${slugRes.value}): GitHub App authentication is only supported for forge='github'.`,
      };
    }
    if (tokenEnvRes.value !== null) {
      return {
        ok: false,
        error: `${prefix} (${slugRes.value}): configure either 'token_env' or GitHub App authentication, not both.`,
      };
    }
    if (appIdRes.value === null || appInstIdRes.value === null) {
      return {
        ok: false,
        error: `${prefix} (${slugRes.value}): both 'github_app_id' and 'github_app_installation_id' are required for GitHub App authentication.`,
      };
    }
    if (Boolean(appKeyEnvRes.value) === Boolean(appKeyFileRes.value)) {
      return {
        ok: false,
        error: `${prefix} (${slugRes.value}): specify exactly one of 'github_app_private_key_env' or 'github_app_private_key_file'.`,
      };
    }
  }

  const depthRes = parseOptionalInt(obj.history_depth, "history_depth", 1, 100_000);
  if (!depthRes.ok) return depthRes;
  const maxSnapsRes = parseOptionalInt(obj.max_snapshots, "max_snapshots", 1, 100);
  if (!maxSnapsRes.ok) return maxSnapsRes;
  const pollRes = parseOptionalInt(obj.poll_interval_seconds, "poll_interval_seconds", 0, 86_400);
  if (!pollRes.ok) return pollRes;

  let trackedBranches: string[] | undefined;
  if (obj.tracked_branches !== undefined && obj.tracked_branches !== null) {
    if (!Array.isArray(obj.tracked_branches)) {
      return {
        ok: false,
        error: `${prefix} (${slugRes.value}): 'tracked_branches' must be a list of branch names or glob patterns.`,
      };
    }
    const deduped: string[] = [];
    const seen = new Set<string>();
    for (const rawPattern of obj.tracked_branches) {
      if (typeof rawPattern !== "string") {
        return {
          ok: false,
          error: `${prefix} (${slugRes.value}): each 'tracked_branches' entry must be a string.`,
        };
      }
      const trimmedPat = rawPattern.trim();
      if (!trimmedPat) continue;
      const patRes = validateBranchPattern(trimmedPat);
      if (!patRes.ok) {
        return { ok: false, error: `${prefix} (${slugRes.value}): ${patRes.error}` };
      }
      if (!seen.has(patRes.value)) {
        seen.add(patRes.value);
        deduped.push(patRes.value);
      }
    }
    if (deduped.length > MAX_TRACKED_BRANCHES) {
      return {
        ok: false,
        error: `${prefix} (${slugRes.value}): 'tracked_branches' supports at most ${MAX_TRACKED_BRANCHES} patterns.`,
      };
    }
    trackedBranches = deduped;
  }

  return {
    ok: true,
    repo: {
      slug: slugRes.value,
      forge,
      default_branch: branchRes.value,
      ...(trackedBranches !== undefined ? { tracked_branches: trackedBranches } : {}),
      clone_url: cloneUrlRes.value,
      ...(credProfileRes.value !== null ? { credential_profile_id: credProfileRes.value } : {}),
      token_env: tokenEnvRes.value,
      webhook_secret_env: webhookEnvRes.value,
      ...(hasGitHubApp
        ? {
            github_app_id: appIdRes.value,
            github_app_installation_id: appInstIdRes.value,
            github_app_private_key_env: appKeyEnvRes.value,
            github_app_private_key_file: appKeyFileRes.value,
          }
        : {}),
      enabled,
      index_enabled: indexEnabled,
      ...(portalEnabled !== undefined ? { portal_enabled: portalEnabled } : {}),
      ...(itemTriggerRebuild !== undefined ? { trigger_rebuild: itemTriggerRebuild } : {}),
      history_depth: depthRes.value,
      max_snapshots: maxSnapsRes.value,
      poll_interval_seconds: pollRes.value,
    },
  };
}

/**
 * Parses and strictly validates a JSON or YAML repository bulk import manifest (1..500 repos).
 */
export function parseBulkReposInput(
  raw: string,
  defaultTriggerRebuild = false,
  opts: { overrideTriggerRebuild?: boolean } = {},
): BulkParseResult {
  const trimmed = raw.trim();
  if (!trimmed) {
    return { ok: false, error: "Paste a JSON or YAML list of repositories to import." };
  }

  let rawRepos: unknown[];
  let triggerRebuildFromDoc: unknown;

  const looksLikeJson = trimmed.startsWith("[") || trimmed.startsWith("{");
  if (looksLikeJson) {
    try {
      const parsed = JSON.parse(trimmed) as unknown;
      if (Array.isArray(parsed)) {
        rawRepos = parsed;
      } else if (parsed && typeof parsed === "object" && Array.isArray((parsed as Record<string, unknown>).repos)) {
        const obj = parsed as Record<string, unknown>;
        rawRepos = obj.repos as unknown[];
        triggerRebuildFromDoc = obj.trigger_rebuild;
      } else {
        return {
          ok: false,
          error: "JSON input must be an array of repository objects or an object with a 'repos' array.",
        };
      }
    } catch (err) {
      return {
        ok: false,
        error: `Invalid JSON syntax: ${err instanceof Error ? err.message : "parse error"}`,
      };
    }
  } else {
    try {
      const parsed = parseYamlReposDocument(trimmed);
      rawRepos = parsed.repos;
      triggerRebuildFromDoc = parsed.trigger_rebuild;
    } catch (err) {
      return {
        ok: false,
        error: `Invalid YAML syntax: ${err instanceof Error ? err.message : "parse error"}`,
      };
    }
  }

  if (rawRepos.length === 0) {
    return { ok: false, error: "At least one repository is required for bulk import." };
  }
  if (rawRepos.length > MAX_BULK_REPOS) {
    return { ok: false, error: `Bulk import is capped at ${MAX_BULK_REPOS} repositories per request (got ${rawRepos.length}).` };
  }

  const repos: RepoCreateInput[] = [];
  const seenKeys = new Set<string>();
  for (let i = 0; i < rawRepos.length; i += 1) {
    const res = validateRepoEntry(rawRepos[i], i);
    if (!res.ok) {
      return res;
    }
    const dedupKey = `${res.repo.forge}:${res.repo.slug}`;
    if (seenKeys.has(dedupKey)) {
      return { ok: false, error: `Duplicate repository '${res.repo.slug}' (${res.repo.forge}) in import payload.` };
    }
    seenKeys.add(dedupKey);
    repos.push(res.repo);
  }

  const manifestTriggerRebuild =
    typeof triggerRebuildFromDoc === "boolean" ? triggerRebuildFromDoc : undefined;
  const triggerRebuild = opts.overrideTriggerRebuild
    ? defaultTriggerRebuild
    : (manifestTriggerRebuild ?? defaultTriggerRebuild);

  return {
    ok: true,
    manifestTriggerRebuild,
    payload: {
      repos,
      trigger_rebuild: triggerRebuild,
    },
  };
}
