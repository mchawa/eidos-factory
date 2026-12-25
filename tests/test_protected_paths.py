"""Tests for unified-diff protected path verification and bypass regressions."""

from __future__ import annotations

from eidos_factory.gatekeeper import (
    extract_patch_paths,
    extract_patch_symlink_paths,
    find_protected_path_violations,
)


def test_protected_paths_detects_violations_and_traversal() -> None:
    """Verify INV-GATEKEEPER-PROTECTED-PATHS: match recursive globs, decode C-escapes/copies/symlinks, skip hunks."""
    patch = """diff --git a/src/app.py b/src/app.py
--- a/src/app.py
+++ b/src/app.py
@@ -1 +1 @@
-a
+b
diff --git a/eidos/policies/zero-llm-sdks.md b/eidos/policies/zero-llm-sdks.md
--- a/eidos/policies/zero-llm-sdks.md
+++ b/eidos/policies/zero-llm-sdks.md
diff --git a/.github/workflows/nested/ci.yml b/.github/workflows/nested/ci.yml
--- /dev/null
+++ b/.github/workflows/nested/ci.yml
diff --git a/old.txt b/CODEOWNERS
rename from old.txt
rename to CODEOWNERS
"""
    paths = extract_patch_paths(patch)
    assert paths == [
        "src/app.py",
        "eidos/policies/zero-llm-sdks.md",
        ".github/workflows/nested/ci.yml",
        "old.txt",
        "CODEOWNERS",
    ]

    patterns = [
        "eidos/policies/**",
        ".github/workflows/**",
        "CODEOWNERS",
        "**/*.sql",
        "config?.yaml",
    ]
    violations = find_protected_path_violations(paths, patterns)
    assert violations == [
        "eidos/policies/zero-llm-sdks.md",
        ".github/workflows/nested/ci.yml",
        "CODEOWNERS",
    ]

    assert find_protected_path_violations(["./db/migrations/001.sql", "config1.yaml"], patterns) == [
        "db/migrations/001.sql",
        "config1.yaml",
    ]
    assert find_protected_path_violations(
        ["../escape.py", "/etc/passwd", "C:/Windows/win.ini", ".", "./."], patterns
    ) == [
        "../escape.py",
        "/etc/passwd",
        "C:/Windows/win.ini",
        ".",
        "./.",
    ]
    assert find_protected_path_violations(["src/normal.py", "tests/test_app.py"], patterns) == []

    # C4 regression 1: Git C-quoted octal escape bypass ("a/C\117DEOWNERS" == "CODEOWNERS")
    octal_patch = (
        'diff --git "a/C\\117DEOWNERS" "b/C\\117DEOWNERS"\n'
        '--- "a/C\\117DEOWNERS"\n'
        '+++ "b/C\\117DEOWNERS"\n'
        "@@ -1 +1 @@\n-old\n+new\n"
    )
    octal_paths = extract_patch_paths(octal_patch)
    assert octal_paths == ["CODEOWNERS"]
    assert find_protected_path_violations(octal_paths, patterns) == ["CODEOWNERS"]

    # C4 regression 2: copy from / copy to with spaces in source filename
    copy_patch = (
        "diff --git a/my safe.txt b/eidos/policies/evil.md\ncopy from my safe.txt\ncopy to eidos/policies/evil.md\n"
    )
    copy_paths = extract_patch_paths(copy_patch)
    assert "eidos/policies/evil.md" in copy_paths
    assert find_protected_path_violations(copy_paths, patterns) == ["eidos/policies/evil.md"]

    # C4 regression 3: tab timestamps, mnemonic prefixes, dir-exact replacement, case-insensitivity
    ts_patch = "--- i/codeowners\t2026-12-25 00:00:00 +0000\n+++ w/eidos/policies\t2026-12-25 00:00:00 +0000\n"
    ts_paths = extract_patch_paths(ts_patch)
    assert ts_paths == ["codeowners", "eidos/policies"]
    assert find_protected_path_violations(ts_paths, patterns) == ["codeowners", "eidos/policies"]

    # C4 regression 4: prefix-less rename to literal a/secret.txt must NOT strip 'a/'
    rename_a_patch = "diff --git a/src.txt b/a/secret.txt\nrename from src.txt\nrename to a/secret.txt\n"
    assert "a/secret.txt" in extract_patch_paths(rename_a_patch)

    # C4 regression 5: mode 120000 symlink detection
    symlink_patch = (
        "diff --git a/link.txt b/link.txt\n"
        "new file mode 120000\n"
        "index 0000000..1234567\n"
        "--- /dev/null\n"
        "+++ b/link.txt\n"
        "@@ -0,0 +1 @@\n"
        "+/etc/passwd\n"
    )
    assert extract_patch_symlink_paths(symlink_patch) == ["link.txt"]

    # M13 regression: SQL comment deletion (`--- ../old comment`) inside a hunk body must NOT false-positive
    sql_patch = (
        "diff --git a/query.txt b/query.txt\n"
        "--- a/query.txt\n"
        "+++ b/query.txt\n"
        "@@ -1,2 +1,2 @@\n"
        "--- ../old comment\n"
        " SELECT 1;\n"
        "+-- new comment\n"
    )
    assert extract_patch_paths(sql_patch) == ["query.txt"]
    assert find_protected_path_violations(extract_patch_paths(sql_patch), patterns) == []

    # Blocker #5 regressions: U+2028/U+2029/U+0085 line separators, embedded ' a/' in filename, malformed diff header
    ls_patch = (
        "diff --git a/eidos/policies/x\u2028y.md b/eidos/policies/x\u2028y.md\n"
        "--- a/eidos/policies/x\u2028y.md\n"
        "+++ b/eidos/policies/x\u2028y.md\n"
    )
    assert find_protected_path_violations(extract_patch_paths(ls_patch), patterns) != []

    embedded_prefix_patch = (
        "diff --git a/eidos/policies/x a/evil.md b/eidos/policies/x a/evil.md\n"
        "--- a/eidos/policies/x a/evil.md\n"
        "+++ b/eidos/policies/x a/evil.md\n"
    )
    assert extract_patch_paths(embedded_prefix_patch) == ["eidos/policies/x a/evil.md"]
    assert find_protected_path_violations(extract_patch_paths(embedded_prefix_patch), patterns) == [
        "eidos/policies/x a/evil.md"
    ]

    malformed_patch = "diff --git only_one_token\nnew file mode 120000\n"
    assert find_protected_path_violations(extract_patch_paths(malformed_patch), patterns) != []
    assert extract_patch_symlink_paths(malformed_patch) != []

    # Warning #8 regression: arbitrary single-component -p1 prefixes (x/CODEOWNERS y/CODEOWNERS)
    custom_prefix_patch = "diff --git x/CODEOWNERS y/CODEOWNERS\n--- x/CODEOWNERS\n+++ y/CODEOWNERS\n"
    assert "CODEOWNERS" in extract_patch_paths(custom_prefix_patch)
    assert "CODEOWNERS" in find_protected_path_violations(extract_patch_paths(custom_prefix_patch), patterns)
