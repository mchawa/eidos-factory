"""Tests for GitHub and GitLab Forge Brokers using httpx.MockTransport."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json

import httpx
import pytest
from pydantic import ValidationError

from eidos_factory.forge_broker import (
    CodePushRequest,
    CommitStatusReport,
    DraftSpecPRRequest,
    FileChange,
    ForgeBrokerError,
    ForgeWebhookAuthError,
    GitHubForgeBroker,
    GitLabForgeBroker,
    PullRequestRef,
    normalize_repo_file_path,
)


def _sign_github(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def test_forge_webhook_auth_and_secret_redaction() -> None:
    """Verify INV-FORGE-WEBHOOK-AUTH and INV-FORGE-NO-SECRET-LEAK across GitHub and GitLab."""
    gh_secret = "gh-super-secret-value"
    gh_token = "ghp-top-secret-token"
    gl_secret = "gl-super-secret-value"
    gl_token = "glpat-top-secret-token"

    gh = GitHubForgeBroker(
        owner="mchawa",
        repo="demo",
        host_env={"GITHUB_TOKEN": gh_token, "GITHUB_WEBHOOK_SECRET": gh_secret},
    )
    gl = GitLabForgeBroker(
        owner="group/sub",
        repo="demo",
        host_env={"GITLAB_TOKEN": gl_token, "GITLAB_WEBHOOK_TOKEN": gl_secret},
        allowed_approvers=["carol", "dave"],
    )
    gl_no_allowlist = GitLabForgeBroker(
        owner="group/sub",
        repo="demo",
        host_env={"GITLAB_TOKEN": gl_token, "GITLAB_WEBHOOK_TOKEN": gl_secret},
    )

    assert gh_token not in repr(gh)
    assert gh_secret not in repr(gh)
    assert gl_token not in repr(gl)
    assert gl_secret not in repr(gl)

    # Strict models forbid bool-as-int coercion
    with pytest.raises(ValidationError):
        PullRequestRef(
            forge="github",
            owner="mchawa",
            repo="demo",
            number=True,  # type: ignore[arg-type]
            branch="b",
            head_sha="s",
            url="https://x",
        )

    # GitHub comment command, maintainer authorization, bot/fenced-code rejection, label, wrong repo, null login
    comment_body = json.dumps(
        {
            "repository": {"full_name": "mchawa/demo"},
            "action": "created",
            "issue": {"number": 42, "state": "open", "pull_request": {}},
            "comment": {
                "body": "Looks good\n/approve-spec",
                "author_association": "OWNER",
                "user": {"login": "alice", "type": "User"},
            },
        }
    ).encode("utf-8")
    ev = gh.verify_and_parse_approval(
        headers={"X-GitHub-Event": "issue_comment", "X-Hub-Signature-256": _sign_github(gh_secret, comment_body)},
        raw_body=comment_body,
    )
    assert ev is not None
    assert (ev.forge, ev.pr_number, ev.approver, ev.trigger) == ("github", 42, "alice", "comment_command")

    # C3 + Warning #7 + NIT #2 regressions: external commenter, Bot, 3/4-backtick fences, 4-space/tab indented code, closed/missing state
    for unauth_payload in (
        {
            "repository": {"full_name": "mchawa/demo"},
            "action": "created",
            "issue": {"number": 42, "state": "open", "pull_request": {}},
            "comment": {
                "body": "/approve-spec",
                "author_association": "NONE",
                "user": {"login": "mallory", "type": "User"},
            },
        },
        {
            "repository": {"full_name": "mchawa/demo"},
            "action": "created",
            "issue": {"number": 42, "state": "open", "pull_request": {}},
            "comment": {
                "body": "/approve-spec",
                "author_association": "OWNER",
                "user": {"login": "bot-app", "type": "Bot"},
            },
        },
        {
            "repository": {"full_name": "mchawa/demo"},
            "action": "created",
            "issue": {"number": 42, "state": "open", "pull_request": {}},
            "comment": {
                "body": "Example:\n```\n/approve-spec\n```",
                "author_association": "OWNER",
                "user": {"login": "alice", "type": "User"},
            },
        },
        {
            "repository": {"full_name": "mchawa/demo"},
            "action": "created",
            "issue": {"number": 42, "state": "open", "pull_request": {}},
            "comment": {
                "body": "````\n```\n/approve-spec\n````",
                "author_association": "OWNER",
                "user": {"login": "alice", "type": "User"},
            },
        },
        {
            "repository": {"full_name": "mchawa/demo"},
            "action": "created",
            "issue": {"number": 42, "state": "open", "pull_request": {}},
            "comment": {
                "body": "    /approve-spec\n\t/approve-spec",
                "author_association": "OWNER",
                "user": {"login": "alice", "type": "User"},
            },
        },
        {
            "repository": {"full_name": "mchawa/demo"},
            "action": "created",
            "issue": {"number": 42, "state": "closed", "pull_request": {}},
            "comment": {
                "body": "/approve-spec",
                "author_association": "OWNER",
                "user": {"login": "alice", "type": "User"},
            },
        },
        {
            "repository": {"full_name": "mchawa/demo"},
            "action": "created",
            "issue": {"number": 42, "pull_request": {}},
            "comment": {
                "body": "/approve-spec",
                "author_association": "OWNER",
                "user": {"login": "alice", "type": "User"},
            },
        },
        {
            "repository": {"full_name": "mchawa/demo"},
            "action": "created",
            "issue": {"number": 42, "state": "open", "pull_request": None},
            "comment": {
                "body": "/approve-spec",
                "author_association": "OWNER",
                "user": {"login": "alice", "type": "User"},
            },
        },
    ):
        raw_unauth = json.dumps(unauth_payload).encode("utf-8")
        assert (
            gh.verify_and_parse_approval(
                headers={"X-GitHub-Event": "issue_comment", "X-Hub-Signature-256": _sign_github(gh_secret, raw_unauth)},
                raw_body=raw_unauth,
            )
            is None
        )

    # H2 regression: trailing newline in secret env is stripped and escaped forms are redacted
    from eidos_factory.forge_broker import redact_secret, resolve_secret_env

    assert resolve_secret_env("T", {"T": "ghp_secret123\n"}) == "ghp_secret123"
    with pytest.raises(ForgeBrokerError, match="control characters"):
        resolve_secret_env("T", {"T": "ghp_part1\npart2"})
    assert "ghp_secret123" not in redact_secret("Illegal header value b'Bearer ghp_secret123\\n'", "ghp_secret123\n")

    wrong_repo_body = comment_body.replace(b"mchawa/demo", b"other/repo")
    assert (
        gh.verify_and_parse_approval(
            headers={
                "X-GitHub-Event": "issue_comment",
                "X-Hub-Signature-256": _sign_github(gh_secret, wrong_repo_body),
            },
            raw_body=wrong_repo_body,
        )
        is None
    )

    null_login_body = json.dumps(
        {
            "repository": {"full_name": "mchawa/demo"},
            "action": "created",
            "issue": {"number": 42, "state": "open", "pull_request": {}},
            "comment": {"body": "/approve-spec", "author_association": "OWNER", "user": {"login": None}},
        }
    ).encode("utf-8")
    assert (
        gh.verify_and_parse_approval(
            headers={
                "X-GitHub-Event": "issue_comment",
                "X-Hub-Signature-256": _sign_github(gh_secret, null_login_body),
            },
            raw_body=null_login_body,
        )
        is None
    )

    label_body = json.dumps(
        {
            "repository": {"full_name": "mchawa/demo"},
            "action": "labeled",
            "label": {"name": "spec:approved"},
            "pull_request": {"number": 7, "state": "open", "head": {"sha": "abc123"}},
            "sender": {"login": "bob", "type": "User"},
        }
    ).encode("utf-8")
    ev_lbl = gh.verify_and_parse_approval(
        headers={"X-GitHub-Event": "pull_request", "X-Hub-Signature-256": _sign_github(gh_secret, label_body)},
        raw_body=label_body,
    )
    assert ev_lbl is not None
    assert (ev_lbl.pr_number, ev_lbl.approver, ev_lbl.head_sha) == (7, "bob", "abc123")

    bool_body = json.dumps(
        {
            "repository": {"full_name": "mchawa/demo"},
            "action": "labeled",
            "label": {"name": "spec:approved"},
            "pull_request": {"number": True, "state": "open", "head": {"sha": "abc123"}},
            "sender": {"login": "bob"},
        }
    ).encode("utf-8")
    assert (
        gh.verify_and_parse_approval(
            headers={"X-GitHub-Event": "pull_request", "X-Hub-Signature-256": _sign_github(gh_secret, bool_body)},
            raw_body=bool_body,
        )
        is None
    )

    with pytest.raises(ForgeWebhookAuthError):
        gh.verify_and_parse_approval(headers={"X-GitHub-Event": "issue_comment"}, raw_body=comment_body)
    with pytest.raises(ForgeWebhookAuthError):
        gh.verify_and_parse_approval(
            headers={"X-GitHub-Event": "issue_comment", "X-Hub-Signature-256": "sha256=invalid-\u00e9"},
            raw_body=comment_body,
        )

    # GitLab note command, empty allowed_approvers fail-closed, GitLab 16+ bot rejection, self-approval, wrong project, system note
    gl_note = json.dumps(
        {
            "project": {"path_with_namespace": "group/sub/demo"},
            "object_kind": "note",
            "user": {"id": 2, "username": "carol", "bot": False},
            "object_attributes": {"noteable_type": "MergeRequest", "note": "/approve-spec"},
            "merge_request": {"iid": 9, "state": "opened", "author_id": 1, "last_commit": {"id": "def456"}},
        }
    ).encode("utf-8")
    # Blocker #3 regression: empty allowed_approvers on GitLab MUST fail closed
    assert gl_no_allowlist.verify_and_parse_approval(headers={"X-Gitlab-Token": gl_secret}, raw_body=gl_note) is None
    gl_ev = gl.verify_and_parse_approval(headers={"X-Gitlab-Token": gl_secret}, raw_body=gl_note)
    assert gl_ev is not None
    assert (gl_ev.forge, gl_ev.pr_number, gl_ev.approver, gl_ev.head_sha) == ("gitlab", 9, "carol", "def456")

    # Self-approval, bot flag, and GitLab 16+ project/group bot usernames rejected even if allowlisted
    gl_self = gl_note.replace(b'"author_id": 1', b'"author_id": 2')
    assert gl.verify_and_parse_approval(headers={"X-Gitlab-Token": gl_secret}, raw_body=gl_self) is None
    gl_bot = gl_note.replace(b'"bot": false', b'"bot": true')
    assert gl.verify_and_parse_approval(headers={"X-Gitlab-Token": gl_secret}, raw_body=gl_bot) is None
    gl_bot_allow = GitLabForgeBroker(
        owner="group/sub",
        repo="demo",
        host_env={"GITLAB_WEBHOOK_TOKEN": gl_secret},
        allowed_approvers=["project_123_bot_deadbeef", "group_42_bot1"],
    )
    for bot_name in ("project_123_bot_deadbeef", "group_42_bot1"):
        raw_bot_user = gl_note.replace(b'"carol"', f'"{bot_name}"'.encode())
        assert (
            gl_bot_allow.verify_and_parse_approval(headers={"X-Gitlab-Token": gl_secret}, raw_body=raw_bot_user) is None
        )

    assert (
        gl.verify_and_parse_approval(
            headers={"X-Gitlab-Token": gl_secret},
            raw_body=gl_note.replace(b"group/sub/demo", b"other/project"),
        )
        is None
    )

    gl_system_note = json.dumps(
        {
            "project": {"path_with_namespace": "group/sub/demo"},
            "object_kind": "note",
            "user": {"username": "carol"},
            "object_attributes": {"noteable_type": "MergeRequest", "note": "/approve-spec", "system": True},
            "merge_request": {"iid": 9, "state": "opened"},
        }
    ).encode("utf-8")
    assert gl.verify_and_parse_approval(headers={"X-Gitlab-Token": gl_secret}, raw_body=gl_system_note) is None

    gl_null_labels = json.dumps(
        {
            "project": {"path_with_namespace": "group/sub/demo"},
            "object_kind": "merge_request",
            "user": {"username": "dave"},
            "object_attributes": {"action": "update", "state": "opened", "iid": 11},
            "changes": {"labels": {"previous": None, "current": None}},
        }
    ).encode("utf-8")
    assert gl.verify_and_parse_approval(headers={"X-Gitlab-Token": gl_secret}, raw_body=gl_null_labels) is None

    gl_label_added = json.dumps(
        {
            "project": {"path_with_namespace": "group/sub/demo"},
            "object_kind": "merge_request",
            "user": {"username": "dave"},
            "object_attributes": {"action": "update", "state": "opened", "iid": 11, "last_commit": {"id": None}},
            "changes": {"labels": {"previous": [], "current": [{"title": "spec:approved"}]}},
        }
    ).encode("utf-8")
    gl_ev_lbl = gl.verify_and_parse_approval(headers={"X-Gitlab-Token": gl_secret}, raw_body=gl_label_added)
    assert gl_ev_lbl is not None
    assert (gl_ev_lbl.pr_number, gl_ev_lbl.trigger, gl_ev_lbl.head_sha) == (11, "label", None)

    # Missing MR state fails closed on GitLab
    gl_no_state = gl_label_added.replace(b'"state": "opened", ', b"")
    assert gl.verify_and_parse_approval(headers={"X-Gitlab-Token": gl_secret}, raw_body=gl_no_state) is None

    with pytest.raises(ForgeWebhookAuthError):
        gl.verify_and_parse_approval(headers={"X-Gitlab-Token": "invalid-\u00e9"}, raw_body=gl_note)

    for bad_path in ("../secret.txt", "dir/", "a\x00b.txt"):
        with pytest.raises(ForgeBrokerError):
            normalize_repo_file_path(bad_path)

    # Token spanning offset 300 must be redacted BEFORE truncating to 300 chars
    pad = "x" * 290

    def _leaking_handler(request: httpx.Request) -> httpx.Response:
        assert gh_token not in str(request.url)
        assert gl_token not in str(request.url)
        leaked = gh_token if "github" in str(request.url) else gl_token
        return httpx.Response(500, text=f"{pad}{leaked}")

    async def _check_redaction() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(_leaking_handler)) as client:
            gh_c = GitHubForgeBroker(
                owner="mchawa",
                repo="demo",
                http_client=client,
                host_env={"GITHUB_TOKEN": gh_token},
                max_retries=1,
                retry_backoff_seconds=0.0,
            )
            with pytest.raises(ForgeBrokerError) as exc_gh:
                await gh_c.get_file_contents("main", "README#frag.md")
            assert "ghp-top" not in str(exc_gh.value)
            assert "[REDACTED]" in str(exc_gh.value)

            gl_c = GitLabForgeBroker(
                owner="group/sub",
                repo="demo",
                http_client=client,
                host_env={"GITLAB_TOKEN": gl_token},
                max_retries=1,
                retry_backoff_seconds=0.0,
            )
            with pytest.raises(ForgeBrokerError) as exc_gl:
                await gl_c.get_file_contents("main", "README.md")
            assert "glpat-top" not in str(exc_gl.value)
            assert "[REDACTED]" in str(exc_gl.value)

    asyncio.run(_check_redaction())


def test_github_and_gitlab_single_pr_lifecycle_and_sha_guard() -> None:
    """Verify INV-FORGE-MERGE-SHA-GUARD and full Option 1 lifecycle for GitHub and GitLab."""
    gh_calls: list[tuple[str, str, dict]] = []
    gh_large_file = False
    gh_null_gql = False

    def _gh_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        gh_calls.append((request.method, request.url.raw_path.decode("ascii"), body))
        path = request.url.path
        if request.method == "GET" and path.endswith("/git/ref/heads/main"):
            return httpx.Response(200, json={"object": {"sha": "base000"}})
        if request.method == "GET" and path.endswith("/git/ref/heads/factory/t1"):
            return httpx.Response(200, json={"object": {"sha": "draft111"}})
        if request.method == "POST" and path.endswith("/git/refs"):
            return httpx.Response(201, json={"ref": body["ref"]})
        if request.method == "GET" and "/git/commits/" in path:
            return httpx.Response(200, json={"tree": {"sha": "tree000"}})
        if request.method == "POST" and path.endswith("/git/blobs"):
            return httpx.Response(201, json={"sha": "blob111"})
        if request.method == "POST" and path.endswith("/git/trees"):
            return httpx.Response(201, json={"sha": "tree111"})
        if request.method == "POST" and path.endswith("/git/commits"):
            return httpx.Response(201, json={"sha": "draft111" if "Draft" in body["message"] else "code222"})
        if request.method == "PATCH" and "/git/refs/heads/" in path:
            return httpx.Response(200, json={"object": {"sha": body["sha"]}})
        if request.method == "POST" and path.endswith("/pulls"):
            return httpx.Response(201, json={"number": 12, "html_url": "https://github.com/m/r/pull/12", "draft": True})
        if request.method == "PATCH" and path.endswith("/pulls/12"):
            return httpx.Response(200, json={"number": 12, "draft": True, "node_id": "PR_node_12"})
        if request.method == "POST" and path == "/api/graphql":
            if gh_null_gql:
                return httpx.Response(200, json={"data": None})
            return httpx.Response(
                200, json={"data": {"markPullRequestReadyForReview": {"pullRequest": {"isDraft": False}}}}
            )
        if request.method == "POST" and "/statuses/" in path:
            return httpx.Response(201, json={"state": body["state"]})
        if request.method == "GET" and "/contents/" in path:
            if gh_large_file:
                return httpx.Response(200, json={"encoding": "none", "content": ""})
            encoded = base64.b64encode(b"delta content").decode("ascii")
            return httpx.Response(200, json={"encoding": "base64", "content": encoded})
        if request.method == "PUT" and path.endswith("/pulls/12/merge"):
            return httpx.Response(200, json={"merged": True, "sha": "merge999"})
        if request.method == "DELETE" and "/git/refs/heads/" in path:
            # Simulate repo with auto-delete head branches enabled
            return httpx.Response(422, text="Reference does not exist")
        return httpx.Response(404, text=f"Unhandled {request.method} {path}")

    gl_calls: list[tuple[str, str, dict]] = []
    gl_parent_override: list[str] | str | None = None
    gl_merge_state = "merged"
    gl_merge_ff = False
    gl_status_dup = False

    def _gl_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        gl_calls.append((request.method, request.url.raw_path.decode("ascii"), body))
        path = request.url.path
        if request.method == "HEAD" and "/repository/files/" in path:
            # C10: Per-file last commit ID differs from branch head SHA 'draft111'
            return httpx.Response(200, headers={"X-Gitlab-Last-Commit-Id": "fileprev777"})
        if request.method == "POST" and path.endswith("/repository/commits"):
            sha = "draft111" if "Draft" in body["commit_message"] else "code222"
            if gl_parent_override == "omit":
                return httpx.Response(201, json={"id": sha})
            parents = gl_parent_override if isinstance(gl_parent_override, list) else ["draft111"]
            return httpx.Response(201, json={"id": sha, "parent_ids": parents})
        if request.method == "POST" and path.endswith("/merge_requests"):
            assert body["title"].startswith("Draft: ")
            return httpx.Response(201, json={"iid": 21, "web_url": "https://gitlab.example/mr/21", "draft": True})
        if request.method == "GET" and "/repository/branches/" in path:
            return httpx.Response(200, json={"commit": {"id": "draft111"}})
        if request.method == "PUT" and path.endswith("/merge_requests/21"):
            assert not body["title"].lower().startswith(("draft:", "draft ", "[draft]", "(draft)"))
            return httpx.Response(200, json={"iid": 21, "title": body["title"], "draft": False})
        if request.method == "POST" and "/statuses/" in path:
            if gl_status_dup:
                return httpx.Response(400, json={"message": "Cannot transition status via :succeed from :success"})
            return httpx.Response(201, json={"status": body["state"]})
        if request.method == "GET" and "/repository/files/" in path:
            return httpx.Response(200, text="gitlab delta content")
        if request.method == "PUT" and path.endswith("/merge_requests/21/merge"):
            if gl_merge_ff:
                return httpx.Response(200, json={"state": gl_merge_state, "sha": "ffmerge888"})
            return httpx.Response(200, json={"state": gl_merge_state, "squash_commit_sha": "glmerge999"})
        return httpx.Response(404, text=f"Unhandled {request.method} {path}")

    async def _run() -> None:
        nonlocal gh_large_file, gh_null_gql, gl_parent_override, gl_merge_state, gl_merge_ff, gl_status_dup
        async with httpx.AsyncClient(transport=httpx.MockTransport(_gh_handler)) as gh_client:
            gh = GitHubForgeBroker(
                owner="mchawa",
                repo="demo",
                api_base_url="https://ghe.example/api/v3",
                http_client=gh_client,
                host_env={"GITHUB_TOKEN": "gh-tok"},
                retry_backoff_seconds=0.0,
            )
            pr = await gh.open_draft_pr(
                DraftSpecPRRequest(
                    branch="factory/t1",
                    title="DLT-2026-001",
                    commit_message="Draft spec",
                    files=[FileChange(path="eidos/deltas/dlt.md", content="---\n", action="create")],
                )
            )
            assert pr.draft is True and pr.head_sha == "draft111"
            assert await gh.get_file_contents("draft111", "eidos/deltas/dlt#1.md") == "delta content"
            assert any("dlt%231.md" in c[1] for c in gh_calls)

            gh_large_file = True
            with pytest.raises(ForgeBrokerError, match="unsupported encoding"):
                await gh.get_file_contents("draft111", "big.bin")
            gh_large_file = False

            # Cross-repo PullRequestRef refused
            wrong_pr = pr.model_copy(update={"repo": "other"})
            with pytest.raises(ForgeBrokerError, match="does not match broker"):
                await gh.merge_pr(wrong_pr, expected_sha="draft111")

            # Stale head SHA fails before pushing
            with pytest.raises(ForgeBrokerError, match="head moved"):
                await gh.push_and_mark_ready(
                    CodePushRequest(
                        pr=pr,
                        expected_head_sha="stale000",
                        title="DLT-2026-001",
                        commit_message="Implement feature",
                        files=[FileChange(path="src/a.py", content="x = 1\n", action="create")],
                    )
                )

            gh_null_gql = True
            with pytest.raises(ForgeBrokerError, match="did not confirm"):
                await gh.push_and_mark_ready(
                    CodePushRequest(
                        pr=pr,
                        expected_head_sha="draft111",
                        title="DLT-2026-001",
                        commit_message="Implement feature",
                        files=[FileChange(path="src/a.py", content="x = 1\n", action="create")],
                    )
                )
            gh_null_gql = False

            ready = await gh.push_and_mark_ready(
                CodePushRequest(
                    pr=pr,
                    expected_head_sha="draft111",
                    title="DLT-2026-001",
                    commit_message="Implement feature",
                    files=[
                        FileChange(path="src/a.py", content="x = 1\n", action="create", executable=True),
                        FileChange(path="src/old.py", action="delete"),
                    ],
                )
            )
            assert ready.draft is False and ready.head_sha == "code222"
            tree_call = next(c for c in reversed(gh_calls) if c[0] == "POST" and c[1].endswith("/git/trees"))
            assert {"path": "src/a.py", "mode": "100755", "type": "blob", "sha": "blob111"} in tree_call[2]["tree"]
            assert {"path": "src/old.py", "mode": "100644", "type": "blob", "sha": None} in tree_call[2]["tree"]

            await gh.set_commit_status(
                CommitStatusReport(
                    sha="code222", context="eidos/spec-approved", state="success", target_url="https://ci"
                )
            )
            gh_status = next(c for c in gh_calls if c[0] == "POST" and "/statuses/" in c[1])
            assert gh_status[2]["context"] == "eidos/spec-approved"
            assert gh_status[2]["target_url"] == "https://ci"

            with pytest.raises(ForgeBrokerError, match="expected_sha"):
                await gh.merge_pr(ready, expected_sha="  ")
            assert await gh.merge_pr(ready, expected_sha="code222") == "merge999"
            merge_call = next(c for c in gh_calls if c[0] == "PUT" and c[1].endswith("/pulls/12/merge"))
            assert merge_call[2] == {"sha": "code222", "merge_method": "squash"}

        async with httpx.AsyncClient(transport=httpx.MockTransport(_gl_handler)) as gl_client:
            gl = GitLabForgeBroker(
                owner="group/sub",
                repo="demo",
                api_base_url="https://gitlab.example/api/v4",
                http_client=gl_client,
                host_env={"GITLAB_TOKEN": "gl-tok"},
                retry_backoff_seconds=0.0,
            )
            mr = await gl.open_draft_pr(
                DraftSpecPRRequest(
                    branch="factory/t1",
                    title="DLT-2026-001",
                    commit_message="Draft spec",
                    files=[FileChange(path="eidos/deltas/dlt.md", content="---\n", action="create")],
                )
            )
            assert mr.number == 21 and mr.draft is True
            assert await gl.get_file_contents("draft111", "eidos/deltas/dlt.md") == "gitlab delta content"

            with pytest.raises(ForgeBrokerError, match="head moved"):
                await gl.push_and_mark_ready(
                    CodePushRequest(
                        pr=mr,
                        expected_head_sha="stale000",
                        title="Draft: DLT-2026-001",
                        commit_message="Implement feature",
                        files=[FileChange(path="src/a.py", content="x = 1\n", action="update")],
                    )
                )

            gl_parent_override = "omit"
            with pytest.raises(ForgeBrokerError, match="parent mismatch"):
                await gl.push_and_mark_ready(
                    CodePushRequest(
                        pr=mr,
                        expected_head_sha="draft111",
                        title="Draft: DLT-2026-001",
                        commit_message="Implement feature",
                        files=[FileChange(path="src/a.py", content="x = 1\n", action="create")],
                    )
                )

            gl_parent_override = ["concurrent999"]
            with pytest.raises(ForgeBrokerError, match="parent mismatch"):
                await gl.push_and_mark_ready(
                    CodePushRequest(
                        pr=mr,
                        expected_head_sha="draft111",
                        title="Draft: DLT-2026-001",
                        commit_message="Implement feature",
                        files=[FileChange(path="src/a.py", content="x = 1\n", action="update")],
                    )
                )
            gl_parent_override = None

            ready_mr = await gl.push_and_mark_ready(
                CodePushRequest(
                    pr=mr,
                    expected_head_sha="draft111",
                    title="[Draft] (Draft) Draft: Draft DLT-2026-001",
                    commit_message="Implement feature",
                    files=[FileChange(path="src/a.py", content="x = 1\n", action="update", executable=True)],
                )
            )
            assert any("/repository/branches/factory%2Ft1" in c[1] for c in gl_calls)
            commit_call = gl_calls[-2]
            assert commit_call[2]["actions"][0]["last_commit_id"] == "fileprev777"
            assert commit_call[2]["actions"][1] == {
                "action": "chmod",
                "file_path": "src/a.py",
                "execute_filemode": True,
            }
            assert ready_mr.draft is False and ready_mr.head_sha == "code222"

            await gl.set_commit_status(
                CommitStatusReport(
                    sha="code222", context="eidos/spec-approved", state="failure", target_url="https://ci"
                )
            )
            gl_status_dup = True
            # Duplicate status transition HTTP 400 succeeds idempotently
            await gl.set_commit_status(
                CommitStatusReport(sha="code222", context="eidos/spec-approved", state="success")
            )
            gl_status_dup = False
            gl_status = next(c for c in gl_calls if c[0] == "POST" and "/statuses/" in c[1])
            assert gl_status[2]["state"] == "failed"
            assert gl_status[2]["name"] == "eidos/spec-approved"
            assert gl_status[2]["target_url"] == "https://ci"

            with pytest.raises(ForgeBrokerError, match="rebase"):
                await gl.merge_pr(ready_mr, expected_sha="code222", method="rebase")

            gl_merge_state = "opened"
            with pytest.raises(ForgeBrokerError, match="did not merge"):
                await gl.merge_pr(ready_mr, expected_sha="code222")
            gl_merge_state = "merged"

            assert await gl.merge_pr(ready_mr, expected_sha="code222") == "glmerge999"
            gl_merge_ff = True
            assert await gl.merge_pr(ready_mr, expected_sha="code222") == "ffmerge888"
            gl_merge_ff = False
            gl_merge = [c for c in gl_calls if c[0] == "PUT" and c[1].endswith("/merge_requests/21/merge")][-1]
            assert gl_merge[2] == {"sha": "code222", "squash": True, "should_remove_source_branch": True}

    asyncio.run(_run())


def test_forge_retries_idempotency_and_pr_closed_webhooks() -> None:
    """Verify rate-limit/5xx retry backoff, idempotent open_draft_pr, and GitHub/GitLab PR-closed webhook parsing."""
    gh_secret = "gh-close-secret"
    gl_secret = "gl-close-secret"
    gh = GitHubForgeBroker(owner="mchawa", repo="demo", host_env={"GITHUB_WEBHOOK_SECRET": gh_secret})
    gl = GitLabForgeBroker(
        owner="group/sub",
        repo="demo",
        host_env={"GITLAB_WEBHOOK_TOKEN": gl_secret},
        allowed_approvers=["alice"],
    )

    # GitHub pull_request closed (merged=True and merged=False)
    for merged in (True, False):
        body = json.dumps(
            {
                "repository": {"full_name": "mchawa/demo"},
                "action": "closed",
                "pull_request": {"number": 55, "merged": merged, "head": {"ref": "factory/ticket-55"}},
            }
        ).encode("utf-8")
        ev = gh.verify_and_parse_pr_closed(
            headers={"X-GitHub-Event": "pull_request", "X-Hub-Signature-256": _sign_github(gh_secret, body)},
            raw_body=body,
        )
        assert ev is not None and (ev.forge, ev.pr_number, ev.merged, ev.branch) == (
            "github",
            55,
            merged,
            "factory/ticket-55",
        )

    # GitLab merge_request merge & close events (reopen ignored)
    for action, state, expected_merged in (("merge", "merged", True), ("close", "closed", False)):
        gl_body = json.dumps(
            {
                "project": {"path_with_namespace": "group/sub/demo"},
                "object_kind": "merge_request",
                "object_attributes": {"action": action, "state": state, "iid": 77, "source_branch": "factory/t77"},
            }
        ).encode("utf-8")
        ev_gl = gl.verify_and_parse_pr_closed(headers={"X-Gitlab-Token": gl_secret}, raw_body=gl_body)
        assert ev_gl is not None and (ev_gl.forge, ev_gl.pr_number, ev_gl.merged, ev_gl.branch) == (
            "gitlab",
            77,
            expected_merged,
            "factory/t77",
        )
    gl_reopen = json.dumps(
        {
            "project": {"path_with_namespace": "group/sub/demo"},
            "object_kind": "merge_request",
            "object_attributes": {"action": "reopen", "state": "opened", "iid": 77},
        }
    ).encode("utf-8")
    assert gl.verify_and_parse_pr_closed(headers={"X-Gitlab-Token": gl_secret}, raw_body=gl_reopen) is None

    # Retries on 429 / 403 rate-limit / 503 + idempotent open_draft_pr on existing branch/PR
    attempts = {"gh": 0, "gl": 0}

    def _gh_retry_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path.endswith("/git/ref/heads/main"):
            attempts["gh"] += 1
            if attempts["gh"] == 1:
                return httpx.Response(429, headers={"Retry-After": "0"}, text="rate limited")
            if attempts["gh"] == 2:
                return httpx.Response(403, headers={"X-RateLimit-Remaining": "0"}, text="secondary limit")
            return httpx.Response(200, json={"object": {"sha": "base000"}})
        if request.method == "POST" and path.endswith("/git/refs"):
            return httpx.Response(422, text="Reference already exists")
        if request.method == "GET" and path.endswith("/pulls"):
            return httpx.Response(
                200,
                json=[
                    {
                        "number": 99,
                        "html_url": "https://github.com/mchawa/demo/pull/99",
                        "draft": True,
                        "head": {"sha": "existing99"},
                    }
                ],
            )
        return httpx.Response(404, text=f"Unhandled {request.method} {path}")

    def _gl_retry_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path.endswith("/repository/commits"):
            attempts["gl"] += 1
            if attempts["gl"] == 1:
                return httpx.Response(503, text="temporarily unavailable")
            return httpx.Response(400, json={"message": "A branch with this name already exists"})
        if request.method == "GET" and path.endswith("/merge_requests"):
            return httpx.Response(
                200,
                json=[
                    {
                        "iid": 44,
                        "web_url": "https://gitlab.example/mr/44",
                        "draft": True,
                        "sha": "gl_existing44",
                    }
                ],
            )
        return httpx.Response(404, text=f"Unhandled {request.method} {path}")

    async def _run_retries() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(_gh_retry_handler)) as c1:
            gh_r = GitHubForgeBroker(
                owner="mchawa",
                repo="demo",
                http_client=c1,
                host_env={"GITHUB_TOKEN": "tok"},
                max_retries=3,
                retry_backoff_seconds=0.0,
            )
            pr = await gh_r.open_draft_pr(
                DraftSpecPRRequest(
                    branch="factory/retry",
                    title="Retry",
                    commit_message="spec",
                    files=[FileChange(path="eidos/deltas/dlt.md", content="x")],
                )
            )
            assert pr.number == 99 and pr.head_sha == "existing99" and attempts["gh"] == 3

        async with httpx.AsyncClient(transport=httpx.MockTransport(_gl_retry_handler)) as c2:
            gl_r = GitLabForgeBroker(
                owner="group/sub",
                repo="demo",
                http_client=c2,
                host_env={"GITLAB_TOKEN": "tok"},
                max_retries=3,
                retry_backoff_seconds=0.0,
            )
            mr = await gl_r.open_draft_pr(
                DraftSpecPRRequest(
                    branch="factory/retry",
                    title="Retry",
                    commit_message="spec",
                    files=[FileChange(path="eidos/deltas/dlt.md", content="x")],
                )
            )
            assert mr.number == 44 and mr.head_sha == "gl_existing44" and attempts["gl"] == 2

    asyncio.run(_run_retries())
