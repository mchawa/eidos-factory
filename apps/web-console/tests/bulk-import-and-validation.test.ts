import { describe, expect, it } from "vitest";

import {
  MAX_BULK_REPOS,
  parseBulkReposInput,
  SAMPLE_BULK_JSON,
  SAMPLE_BULK_YAML,
} from "../app/lib/bulk-import";
import {
  formatBytes,
  formatDuration,
  formatDurationMs,
  formatJobDuration,
  formatRelativeAge,
  shortHash,
  stateTone,
} from "../app/lib/format";
import {
  parseIntStrict,
  parseTrackedBranchesInput,
  validateBranchName,
  validateBranchPattern,
  validateEnvVarRef,
  validateHttpsCloneUrl,
  validatePublicApiUrl,
  validateRepoSlug,
} from "../app/lib/validation";

describe("Bulk JSON/YAML repository import parser", () => {
  it("parses valid JSON and YAML sample manifests", () => {
    const jsonRes = parseBulkReposInput(SAMPLE_BULK_JSON);
    expect(jsonRes.ok).toBe(true);
    if (jsonRes.ok) {
      expect(jsonRes.payload.repos).toHaveLength(2);
      expect(jsonRes.payload.trigger_rebuild).toBe(true);
      expect(jsonRes.payload.repos[0]?.slug).toBe("acme/payments");
      expect(jsonRes.payload.repos[0]?.tracked_branches).toEqual(["main", "release/*"]);
      expect(jsonRes.payload.repos[1]?.history_depth).toBe(250);
    }

    const yamlRes = parseBulkReposInput(SAMPLE_BULK_YAML);
    expect(yamlRes.ok).toBe(true);
    if (yamlRes.ok) {
      expect(yamlRes.payload.repos).toHaveLength(2);
      expect(yamlRes.payload.trigger_rebuild).toBe(true);
      expect(yamlRes.payload.repos[0]?.tracked_branches).toEqual(["main", "release/*"]);
      expect(yamlRes.payload.repos[1]?.forge).toBe("gitlab");
    }

    // Top-level YAML sequence with comments and quoted values
    const seqYaml = [
      "# Team repositories",
      "- slug: 'acme/alpha' # inline comment",
      "  forge: github",
      "  tracked_branches: [main, release/*]",
      '  clone_url: "https://github.com/acme/alpha.git"',
      "  enabled: true",
      "  history_depth: null",
      "- slug: acme/beta",
      "  forge: bare_git",
      "  clone_url: https://git.internal/acme/beta.git",
    ].join("\n");
    const seqRes = parseBulkReposInput(seqYaml, false);
    expect(seqRes.ok).toBe(true);
    if (seqRes.ok) {
      expect(seqRes.payload.repos).toHaveLength(2);
      expect(seqRes.payload.repos[0]?.tracked_branches).toEqual(["main", "release/*"]);
      expect(seqRes.payload.repos[0]?.history_depth).toBeNull();
      expect(seqRes.payload.repos[1]?.forge).toBe("bare_git");
    }

    // Standard multi-line YAML block lists (both 2-space indented and same-indent) + explicit empty tracked_branches: []
    const blockListYaml = [
      "trigger_rebuild: false",
      "repos:",
      "  - slug: acme/indented",
      "    forge: github",
      "    tracked_branches:",
      "      - main",
      "      - 'release/*'",
      '      - "hotfix/**" # trailing comment',
      "  - slug: acme/same-indent",
      "    forge: gitlab",
      "    tracked_branches:",
      "    - trunk",
      "    - release/v2",
      "  - slug: acme/explicit-reset",
      "    forge: github",
      "    tracked_branches: []",
      "  - slug: acme/preserve-omitted",
      "    forge: github",
    ].join("\n");
    const blockRes = parseBulkReposInput(blockListYaml);
    expect(blockRes.ok).toBe(true);
    if (blockRes.ok) {
      expect(blockRes.payload.trigger_rebuild).toBe(false);
      expect(blockRes.payload.repos).toHaveLength(4);
      expect(blockRes.payload.repos[0]?.tracked_branches).toEqual(["main", "release/*", "hotfix/**"]);
      expect(blockRes.payload.repos[1]?.tracked_branches).toEqual(["trunk", "release/v2"]);
      expect(blockRes.payload.repos[2]?.tracked_branches).toEqual([]);
      expect(blockRes.payload.repos[3]?.tracked_branches).toBeUndefined();
    }

    // JSON explicit tracked_branches: [] is preserved (to allow reset-to-default on bulk upsert)
    const jsonEmptyBranches = parseBulkReposInput(
      JSON.stringify([{ slug: "acme/reset-me", forge: "github", tracked_branches: [] }]),
    );
    expect(jsonEmptyBranches.ok).toBe(true);
    if (jsonEmptyBranches.ok) {
      expect(jsonEmptyBranches.payload.repos[0]?.tracked_branches).toEqual([]);
    }
  });

  it("rejects duplicate repos, oversized batches, non-HTTPS clone URLs, and denylisted env refs", () => {
    expect(parseBulkReposInput("").ok).toBe(false);
    expect(parseBulkReposInput("[]").ok).toBe(false);

    const dup = parseBulkReposInput(
      JSON.stringify([
        { slug: "acme/api", forge: "github" },
        { slug: "acme/api", forge: "github" },
      ]),
    );
    expect(dup.ok).toBe(false);

    const badUrl = parseBulkReposInput(
      JSON.stringify([
        { slug: "acme/api", forge: "github", clone_url: "http://github.com/acme/api.git" },
      ]),
    );
    expect(badUrl.ok).toBe(false);

    const badCredUrl = parseBulkReposInput(
      JSON.stringify([
        { slug: "acme/api", forge: "github", clone_url: "https://user:pass@github.com/acme/api.git" },
      ]),
    );
    expect(badCredUrl.ok).toBe(false);

    const badEnv = parseBulkReposInput(
      JSON.stringify([
        { slug: "acme/api", forge: "github", token_env: "S3_SECRET_ACCESS_KEY" },
      ]),
    );
    expect(badEnv.ok).toBe(false);

    const badPattern = parseBulkReposInput(
      JSON.stringify([
        { slug: "acme/api", forge: "github", tracked_branches: ["release/***"] },
      ]),
    );
    expect(badPattern.ok).toBe(false);

    const tooMany = Array.from({ length: MAX_BULK_REPOS + 1 }, (_, idx) => ({
      slug: `acme/repo-${idx}`,
      forge: "github",
    }));
    const capRes = parseBulkReposInput(JSON.stringify(tooMany));
    expect(capRes.ok).toBe(false);
  });
});

describe("Validation and formatting helpers", () => {
  it("validates slugs, branches, HTTPS URLs, env-var references, and strict integers", () => {
    expect(validateRepoSlug("Acme/Payments")).toEqual({ ok: true, value: "acme/payments" });
    expect(validateRepoSlug("invalid-slug").ok).toBe(false);
    expect(validateRepoSlug("acme/../evil").ok).toBe(false);

    expect(validateBranchName("main")).toEqual({ ok: true, value: "main" });
    expect(validateBranchName("-u=evil").ok).toBe(false);
    expect(validateBranchName("a..b").ok).toBe(false);
    expect(validateBranchName(".hidden").ok).toBe(false);
    expect(validateBranchName("bad.").ok).toBe(false);
    expect(validateBranchName("a/.hidden").ok).toBe(false);
    expect(validateBranchName("a.lock/b").ok).toBe(false);
    expect(validateBranchName("bad@{1}").ok).toBe(false);
    expect(validateBranchName("bad]name").ok).toBe(false);
    expect(validateBranchName("café").ok).toBe(false);
    expect(validateBranchName("feat/🚀").ok).toBe(false);

    expect(validateBranchPattern("release/*")).toEqual({ ok: true, value: "release/*" });
    expect(validateBranchPattern("release/**")).toEqual({ ok: true, value: "release/**" });
    expect(validateBranchPattern("release/***").ok).toBe(false);
    expect(validateBranchPattern("a..b").ok).toBe(false);
    expect(validateBranchPattern("a/.hidden").ok).toBe(false);
    expect(validateBranchPattern("a.lock/b").ok).toBe(false);
    expect(validateBranchPattern("release/[12]").ok).toBe(false);
    expect(validateBranchPattern("release/bad]1").ok).toBe(false);
    expect(validateBranchPattern("release/café").ok).toBe(false);
    expect(parseTrackedBranchesInput("main, release/*, main", "main")).toEqual({
      ok: true,
      value: ["main", "release/*"],
    });
    expect(parseTrackedBranchesInput("", "trunk")).toEqual({ ok: true, value: ["trunk"] });

    expect(validateHttpsCloneUrl("https://github.com/acme/api.git").ok).toBe(true);
    expect(validateHttpsCloneUrl("file:///tmp/repo").ok).toBe(false);
    expect(validateHttpsCloneUrl("ssh://git@github.com/acme/api.git").ok).toBe(false);
    expect(validateHttpsCloneUrl("", { required: true }).ok).toBe(false);

    expect(validatePublicApiUrl("https://index.acme.internal/")).toEqual({
      ok: true,
      value: "https://index.acme.internal",
    });
    expect(validatePublicApiUrl("https://user:pass@index.acme.internal").ok).toBe(false);
    expect(validatePublicApiUrl("ftp://index.acme.internal").ok).toBe(false);

    expect(validateEnvVarRef("GITHUB_TOKEN", "token_env")).toEqual({
      ok: true,
      value: "GITHUB_TOKEN",
    });
    expect(validateEnvVarRef("raw-secret-value", "token_env").ok).toBe(false);
    expect(validateEnvVarRef("DATABASE_URL", "token_env").ok).toBe(false);
    expect(validateEnvVarRef("ADMIN_API_TOKEN", "webhook_secret_env").ok).toBe(false);
    expect(validateEnvVarRef("S3_ACCESS_KEY_ID", "token_env").ok).toBe(false);
    expect(validateEnvVarRef("KUBERNETES_SERVICE_HOST", "token_env").ok).toBe(false);

    expect(parseIntStrict("42", { min: 1, max: 100 })).toBe(42);
    expect(parseIntStrict("42.5", { min: 1, max: 100 })).toBeNull();
    expect(parseIntStrict("", { defaultValue: 10 })).toBe(10);
  });

  it("formats tones, hashes, byte sizes, durations, and relative ages", () => {
    expect(stateTone("succeeded")).toBe("success");
    expect(stateTone("running")).toBe("info");
    expect(stateTone("queued")).toBe("warning");
    expect(stateTone("failed")).toBe("danger");
    expect(stateTone("cancelled")).toBe("neutral");

    expect(shortHash("abcdef1234567890", 8)).toBe("abcdef12");
    expect(shortHash(null)).toBe("—");
    expect(formatBytes(1024)).toBe("1.0 KiB");
    expect(formatBytes(1024 * 1024)).toBe("1.0 MiB");
    expect(formatDuration(90)).toBe("1m 30s");
    expect(formatDurationMs(450)).toBe("450ms");
    expect(
      formatJobDuration("2026-12-30T12:00:00Z", "2026-12-30T12:01:30Z"),
    ).toBe("1m 30s");
    expect(
      formatRelativeAge("2026-12-30T11:55:00Z", Date.parse("2026-12-30T12:00:00Z")),
    ).toBe("5m ago");
    expect(
      formatRelativeAge("2026-12-30T12:10:00Z", Date.parse("2026-12-30T12:00:00Z")),
    ).toBe("in 10m");
  });
});
