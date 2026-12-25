"""Tests for unified-diff protected path verification."""

from __future__ import annotations

from eidos_factory.gatekeeper import extract_patch_paths, find_protected_path_violations


def test_protected_paths_detects_violations_and_traversal() -> None:
    """Verify INV-GATEKEEPER-PROTECTED-PATHS: match recursive globs and fail closed on traversal."""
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
    assert find_protected_path_violations(["../escape.py", "/etc/passwd", "C:/Windows/win.ini"], patterns) == [
        "../escape.py",
        "/etc/passwd",
        "C:/Windows/win.ini",
    ]
    assert find_protected_path_violations(["src/normal.py", "tests/test_app.py"], patterns) == []
