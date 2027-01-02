"""Typed domain records, constants, validation helpers, and errors shared across DB services (zero ORM imports)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, cast

ForgeKind = Literal["github", "gitlab", "bare_git"]
DiscoveryForgeKind = Literal["github", "gitlab"]
CredentialAuthKind = Literal["pat", "github_app"]
TriggerSource = Literal["webhook", "poll", "admin", "bulk"]
JobStatus = Literal["queued", "running", "succeeded", "failed", "cancelled"]
TokenRole = Literal["read", "admin"]
TokenScopeMode = Literal["all_repos", "selected_repos"]

VALID_FORGES: frozenset[str] = frozenset({"github", "gitlab", "bare_git"})
VALID_DISCOVERY_FORGES: frozenset[str] = frozenset({"github", "gitlab"})
VALID_CREDENTIAL_FORGES: frozenset[str] = frozenset({"github", "gitlab"})
VALID_CREDENTIAL_AUTH_KINDS: frozenset[str] = frozenset({"pat", "github_app"})
VALID_TRIGGER_SOURCES: frozenset[str] = frozenset({"webhook", "poll", "admin", "bulk"})
VALID_JOB_STATUSES: frozenset[str] = frozenset({"queued", "running", "succeeded", "failed", "cancelled"})
VALID_TOKEN_ROLES: frozenset[str] = frozenset({"read", "admin"})
VALID_TOKEN_SCOPE_MODES: frozenset[str] = frozenset({"all_repos", "selected_repos"})

# Negative int64 keys so session-level advisory locks never collide with positive repo_id locks.
POLLER_LEADER_LOCK_KEY: int = -4540740
DISCOVERY_LEADER_LOCK_KEY: int = -4540741

MAX_DISCOVERY_REGEX_LEN: int = 256
MAX_DISCOVERY_TOPICS: int = 32
MAX_DISCOVERY_REGEX_TARGET_LEN: int = 512

_HEX_64_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_GITHUB_ORG_RE = re.compile(r"\A[a-z0-9](?:[a-z0-9-]{0,37}[a-z0-9])?\Z")
_GITLAB_GROUP_SEGMENT_RE = re.compile(r"\A[a-z0-9_][a-z0-9._-]{0,127}\Z")
_TOPIC_RE = re.compile(r"\A[a-z0-9][a-z0-9._-]{0,63}\Z")
_CREDENTIAL_NAME_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._ -]{0,119}\Z")
_BRACE_QUANTIFIER_RE = re.compile(r"\{(\d+)(?:,(\d*))?\}")
_MAX_ERROR_MESSAGE_LEN = 4000
_MAX_UNBOUNDED_UNANCHORED = 1
_MAX_UNBOUNDED_ANCHORED = 2
_MAX_DOT_WILDCARDS = 1
_MAX_BOUNDED_BRANCH_PRODUCT = 32
_MAX_QUADRATIC_BRANCH_PRODUCT = 4
_MAX_QUANTIFIER_BOUND = 64


class JobStateConflictError(RuntimeError):
    """Raised when an index job state transition (retry/cancel) conflicts with its current status."""


class CredentialInUseError(RuntimeError):
    """Raised when deleting a forge_credentials profile still referenced by repos or discovery_sources."""


def _utc_now() -> datetime:
    return datetime.now(UTC)


def ensure_utc(value: datetime | None) -> datetime | None:
    """Normalize a datetime to timezone-aware UTC."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def normalize_repo_slug(slug: str) -> str:
    """Normalize a repository slug to trimmed lowercase without outer slashes."""
    cleaned = slug.strip().strip("/").lower()
    if not cleaned:
        raise ValueError("Repository slug must not be empty.")
    return cleaned


def validate_forge(forge: str) -> ForgeKind:
    """Validate that forge is one of github, gitlab, or bare_git."""
    if forge not in VALID_FORGES:
        raise ValueError(f"Unsupported forge '{forge}'; expected one of {sorted(VALID_FORGES)}.")
    return cast(ForgeKind, forge)


def validate_trigger_source(trigger_source: str) -> TriggerSource:
    """Validate index_jobs trigger_source."""
    if trigger_source not in VALID_TRIGGER_SOURCES:
        raise ValueError(
            f"Unsupported trigger_source '{trigger_source}'; expected one of {sorted(VALID_TRIGGER_SOURCES)}."
        )
    return cast(TriggerSource, trigger_source)


def validate_job_status(status: str) -> JobStatus:
    """Validate index_jobs status."""
    if status not in VALID_JOB_STATUSES:
        raise ValueError(f"Unsupported job status '{status}'; expected one of {sorted(VALID_JOB_STATUSES)}.")
    return cast(JobStatus, status)


def validate_repo_bounds(
    *,
    history_depth: int | None = None,
    max_snapshots: int | None = None,
    poll_interval_seconds: int | None = None,
) -> None:
    """Validate optional per-repo override bounds matching DB CHECK constraints."""
    if history_depth is not None and not (1 <= history_depth <= 100_000):
        raise ValueError("history_depth must be between 1 and 100000.")
    if max_snapshots is not None and not (1 <= max_snapshots <= 100):
        raise ValueError("max_snapshots must be between 1 and 100.")
    if poll_interval_seconds is not None and not (0 <= poll_interval_seconds <= 86_400):
        raise ValueError("poll_interval_seconds must be between 0 and 86400.")


def validate_server_settings_bounds(
    *,
    default_history_depth: int | None = None,
    default_max_snapshots: int | None = None,
    default_poll_interval_seconds: int | None = None,
    default_rate_limit_rpm: int | None = None,
    presigned_ttl_seconds: int | None = None,
) -> None:
    """Validate server_settings bounds matching DB CHECK constraints."""
    if default_history_depth is not None and not (1 <= default_history_depth <= 100_000):
        raise ValueError("default_history_depth must be between 1 and 100000.")
    if default_max_snapshots is not None and not (1 <= default_max_snapshots <= 100):
        raise ValueError("default_max_snapshots must be between 1 and 100.")
    if default_poll_interval_seconds is not None and not (0 <= default_poll_interval_seconds <= 86_400):
        raise ValueError("default_poll_interval_seconds must be between 0 and 86400.")
    if default_rate_limit_rpm is not None and not (1 <= default_rate_limit_rpm <= 100_000):
        raise ValueError("default_rate_limit_rpm must be between 1 and 100000.")
    if presigned_ttl_seconds is not None and not (30 <= presigned_ttl_seconds <= 3600):
        raise ValueError("presigned_ttl_seconds must be between 30 and 3600.")


def validate_token_policy(
    *,
    role: str,
    scope_mode: str,
    token_hash: str,
    rate_limit_rpm: int | None = None,
) -> tuple[TokenRole, TokenScopeMode, str]:
    """Validate api_tokens role, scope_mode, SHA-256 hash, and rate_limit_rpm."""
    if role not in VALID_TOKEN_ROLES:
        raise ValueError(f"Unsupported token role '{role}'; expected 'read' or 'admin'.")
    if scope_mode not in VALID_TOKEN_SCOPE_MODES:
        raise ValueError(f"Unsupported scope_mode '{scope_mode}'; expected 'all_repos' or 'selected_repos'.")
    if role == "admin" and scope_mode != "all_repos":
        raise ValueError("Admin tokens must use scope_mode='all_repos'.")
    clean_hash = token_hash.strip().lower()
    if not _HEX_64_RE.fullmatch(clean_hash):
        raise ValueError("token_hash must be a 64-character lowercase SHA-256 hex digest.")
    if rate_limit_rpm is not None and not (1 <= rate_limit_rpm <= 100_000):
        raise ValueError("rate_limit_rpm must be between 1 and 100000.")
    return cast(TokenRole, role), cast(TokenScopeMode, scope_mode), clean_hash


def validate_discovery_forge(forge: str) -> DiscoveryForgeKind:
    """Validate that a discovery source forge is either 'github' or 'gitlab'."""
    if forge not in VALID_DISCOVERY_FORGES:
        raise ValueError(f"Unsupported discovery forge '{forge}'; expected 'github' or 'gitlab'.")
    return cast(DiscoveryForgeKind, forge)


def validate_org_or_group(forge: str, org_or_group: str) -> str:
    """Validate and normalize a GitHub org login or GitLab group/subgroup path."""
    valid_forge = validate_discovery_forge(forge)
    if not isinstance(org_or_group, str):
        raise ValueError("'org_or_group' must be a string.")
    cleaned = org_or_group.strip().strip("/").lower()
    if not cleaned:
        raise ValueError("'org_or_group' must not be empty.")
    if ".." in cleaned or "\\" in cleaned or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
        raise ValueError(f"Invalid 'org_or_group': {org_or_group!r}")
    if valid_forge == "github":
        if "/" in cleaned or not _GITHUB_ORG_RE.fullmatch(cleaned):
            raise ValueError(
                f"Invalid GitHub organization name {org_or_group!r}; expected a single 1..39 character org login."
            )
        return cleaned
    segments = cleaned.split("/")
    for seg in segments:
        if seg in ("", ".", "..") or seg.endswith(".git") or not _GITLAB_GROUP_SEGMENT_RE.fullmatch(seg):
            raise ValueError(f"Invalid GitLab group segment {seg!r} in {org_or_group!r}.")
    return cleaned


def validate_topic_filter(topics: Any) -> tuple[str, ...]:
    """Validate and deduplicate optional lowercase repository topic filters."""
    if topics is None:
        return ()
    if isinstance(topics, (str, bytes)) or not isinstance(topics, (list, tuple, set, frozenset)):
        raise ValueError("'topic_filter' must be a list of topic strings.")
    deduped: list[str] = []
    seen: set[str] = set()
    for raw in topics:
        if not isinstance(raw, str):
            raise ValueError("'topic_filter' entries must be strings.")
        cleaned = raw.strip().lower()
        if not cleaned:
            continue
        if not _TOPIC_RE.fullmatch(cleaned):
            raise ValueError(f"Invalid topic filter entry {raw!r}; use lowercase alphanumeric, '.', '_', or '-'.")
        if cleaned not in seen:
            seen.add(cleaned)
            deduped.append(cleaned)
    if len(deduped) > MAX_DISCOVERY_TOPICS:
        raise ValueError(f"'topic_filter' supports at most {MAX_DISCOVERY_TOPICS} topics.")
    return tuple(deduped)


def validate_discovery_bounds(*, sync_interval_seconds: int | None = None) -> None:
    """Validate discovery_sources bounds matching DB CHECK constraints (0 = manual only, or 60..86400)."""
    if sync_interval_seconds is not None and not (
        sync_interval_seconds == 0 or (60 <= sync_interval_seconds <= 86_400)
    ):
        raise ValueError("sync_interval_seconds must be 0 (manual only) or between 60 and 86400.")


def validate_credential_forge(forge: str) -> DiscoveryForgeKind:
    """Validate that a forge credential profile targets 'github' or 'gitlab'."""
    if forge not in VALID_CREDENTIAL_FORGES:
        raise ValueError(f"Unsupported credential forge '{forge}'; expected 'github' or 'gitlab'.")
    return cast(DiscoveryForgeKind, forge)


def validate_credential_auth_kind(auth_kind: str) -> CredentialAuthKind:
    """Validate that a forge credential profile auth_kind is 'pat' or 'github_app'."""
    if auth_kind not in VALID_CREDENTIAL_AUTH_KINDS:
        raise ValueError(f"Unsupported credential auth_kind '{auth_kind}'; expected 'pat' or 'github_app'.")
    return cast(CredentialAuthKind, auth_kind)


def validate_credential_name(name: str) -> str:
    """Validate and normalize a forge credential profile name (slug or short label, zero PEM/control chars)."""
    if not isinstance(name, str):
        raise ValueError("'name' must be a string.")
    cleaned = name.strip()
    if not cleaned:
        raise ValueError("'name' must not be empty.")
    from factory_core.security.guards import contains_pem_material

    if contains_pem_material(cleaned):
        raise ValueError("'name' must not contain raw private key or PEM material.")
    if not _CREDENTIAL_NAME_RE.fullmatch(cleaned):
        raise ValueError(
            "'name' must be 1..120 characters starting with a letter or digit "
            "(allowed: letters, digits, spaces, '.', '_', '-')."
        )
    return cleaned


@dataclass(slots=True)
class _RegexFrame:
    has_quantifier: bool = False
    has_alternation: bool = False
    alt_count: int = 1
    started_after_unbounded: bool = False
    cur_ends_unbounded: bool = False
    any_ends_unbounded: bool = False
    cur_branch_has_non_nullable: bool = False
    any_branch_nullable: bool = False


def _consume_quantifier(pattern: str, idx: int) -> tuple[bool, bool, int, int | None, int]:
    """Inspect a quantifier starting at ``idx``.

    Returns ``(is_quant, repeats_gt_1_or_unbounded, min_val, max_val_or_None, end_idx)``.
    """
    ch = pattern[idx]
    if ch == "+":
        end = idx + 1
        if end < len(pattern) and pattern[end] == "+":
            raise ValueError("Possessive quantifiers are not permitted in discovery regexes.")
        if end < len(pattern) and pattern[end] == "?":
            end += 1
        return True, True, 1, None, end
    if ch == "*":
        end = idx + 1
        if end < len(pattern) and pattern[end] == "+":
            raise ValueError("Possessive quantifiers are not permitted in discovery regexes.")
        if end < len(pattern) and pattern[end] == "?":
            end += 1
        return True, True, 0, None, end
    if ch == "?":
        end = idx + 1
        if end < len(pattern) and pattern[end] == "+":
            raise ValueError("Possessive quantifiers are not permitted in discovery regexes.")
        if end < len(pattern) and pattern[end] == "?":
            end += 1
        return True, False, 0, 1, end
    if ch == "{":
        match = _BRACE_QUANTIFIER_RE.match(pattern, idx)
        if match is not None:
            min_val = int(match.group(1))
            max_raw = match.group(2)
            if min_val > _MAX_QUANTIFIER_BOUND:
                raise ValueError(f"Quantifier lower bound exceeds {_MAX_QUANTIFIER_BOUND} in discovery regex.")
            if max_raw is None:
                max_val: int | None = min_val
                repeats = min_val > 1
            elif max_raw == "":
                max_val = None
                repeats = True
            else:
                max_val = int(max_raw)
                if max_val < min_val:
                    raise ValueError(f"Invalid quantifier range in discovery regex: {match.group(0)!r}.")
                if max_val > _MAX_QUANTIFIER_BOUND:
                    raise ValueError(f"Quantifier upper bound exceeds {_MAX_QUANTIFIER_BOUND} in discovery regex.")
                repeats = max_val > 1
            end = match.end()
            if end < len(pattern) and pattern[end] == "+":
                raise ValueError("Possessive quantifiers are not permitted in discovery regexes.")
            if end < len(pattern) and pattern[end] == "?":
                end += 1
            return True, repeats, min_val, max_val, end
    return False, False, 1, 1, idx


def validate_safe_regex(pattern: str | None, *, label: str = "regex") -> str | None:
    """Validate a discovery include/exclude regex against syntax errors and catastrophic backtracking (ReDoS).

    Rejects patterns longer than MAX_DISCOVERY_REGEX_LEN, control chars, lookarounds, backreferences,
    conditional/atomic groups, possessive quantifiers, nested quantifiers, any quantified alternation
    (including nested or exact ``{n}`` repetitions), bounded quantifier/alternation branching products > 32,
    more than 1 dot wildcard, consecutive unbounded quantifiers (including across alternation branches and
    nullable atoms/groups), more than 1 unbounded quantifier in unanchored/top-level-alternation patterns,
    or more than 2 in start-anchored (``^`` or ``\\A``) patterns.
    """
    if pattern is None:
        return None
    if not isinstance(pattern, str):
        raise ValueError(f"'{label}' must be a string.")
    cleaned = pattern.strip()
    if not cleaned:
        return None
    if len(cleaned) > MAX_DISCOVERY_REGEX_LEN:
        raise ValueError(f"'{label}' exceeds maximum length of {MAX_DISCOVERY_REGEX_LEN} characters.")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
        raise ValueError(f"'{label}' must not contain control characters.")

    frames: list[_RegexFrame] = [_RegexFrame()]
    unbounded_count = 0
    dot_wildcard_count = 0
    branch_product = 1
    prev_was_unbounded = False
    idx = 0
    length = len(cleaned)

    def _apply_atom(
        *,
        saved_prev_unbounded: bool,
        atom_ends_unbounded: bool,
        atom_nullable: bool,
        is_dot: bool,
        is_group: bool,
        closed_frame: _RegexFrame | None,
    ) -> None:
        nonlocal idx, unbounded_count, dot_wildcard_count, branch_product, prev_was_unbounded
        is_quant, repeats, min_val, max_val, end_idx = (
            _consume_quantifier(cleaned, idx) if idx < length else (False, False, 1, 1, idx)
        )
        cur = frames[-1]
        if is_quant:
            if is_group and closed_frame is not None:
                if repeats and closed_frame.has_quantifier:
                    raise ValueError(f"'{label}' contains nested quantifiers which risk ReDoS backtracking.")
                if closed_frame.has_alternation:
                    raise ValueError(f"'{label}' contains a quantified alternation which risks ReDoS backtracking.")
                if repeats and atom_nullable:
                    raise ValueError(f"'{label}' repeats a nullable group which risks ReDoS backtracking.")
            if max_val is None:
                if saved_prev_unbounded:
                    raise ValueError(
                        f"'{label}' contains consecutive unbounded quantifiers which risk ReDoS backtracking."
                    )
                unbounded_count += 1
                if unbounded_count > _MAX_UNBOUNDED_ANCHORED:
                    raise ValueError(
                        f"'{label}' exceeds maximum allowed unbounded quantifiers ({_MAX_UNBOUNDED_ANCHORED})."
                    )
                if is_dot:
                    dot_wildcard_count += 1
                    if dot_wildcard_count > _MAX_DOT_WILDCARDS:
                        raise ValueError(f"'{label}' exceeds maximum allowed dot wildcards ({_MAX_DOT_WILDCARDS}).")
                prev_was_unbounded = True
                cur.cur_ends_unbounded = True
            else:
                if max_val > min_val:
                    branch_product *= max_val - min_val + 1
                    if branch_product > _MAX_BOUNDED_BRANCH_PRODUCT:
                        raise ValueError(
                            f"'{label}' exceeds maximum allowed quantifier branching budget "
                            f"({_MAX_BOUNDED_BRANCH_PRODUCT})."
                        )
                if min_val == 0 or atom_nullable:
                    prev_was_unbounded = saved_prev_unbounded or atom_ends_unbounded
                    cur.cur_ends_unbounded = prev_was_unbounded
                else:
                    prev_was_unbounded = atom_ends_unbounded
                    cur.cur_ends_unbounded = atom_ends_unbounded
                    cur.cur_branch_has_non_nullable = True
            cur.has_quantifier = True
            idx = end_idx
            return

        if atom_nullable:
            prev_was_unbounded = saved_prev_unbounded or atom_ends_unbounded
            cur.cur_ends_unbounded = prev_was_unbounded
        else:
            prev_was_unbounded = atom_ends_unbounded
            cur.cur_ends_unbounded = atom_ends_unbounded
            cur.cur_branch_has_non_nullable = True

    while idx < length:
        ch = cleaned[idx]
        if ch == "\\":
            if idx + 1 >= length:
                raise ValueError(f"'{label}' ends with a dangling escape backslash.")
            nxt = cleaned[idx + 1]
            if nxt in "123456789":
                raise ValueError(f"'{label}' must not contain backreferences (\\{nxt}).")
            saved_prev = prev_was_unbounded
            idx += 2
            if nxt in ("b", "B", "A", "Z"):
                # Zero-width assertions do not break adjacency between unbounded quantifiers.
                continue
            _apply_atom(
                saved_prev_unbounded=saved_prev,
                atom_ends_unbounded=False,
                atom_nullable=False,
                is_dot=False,
                is_group=False,
                closed_frame=None,
            )
            continue

        if ch in ("^", "$"):
            idx += 1
            continue

        if ch == "[":
            saved_prev = prev_was_unbounded
            char_class_start = idx + 1 if idx + 1 < length and cleaned[idx + 1] == "^" else idx
            idx += 1
            closed_bracket = False
            while idx < length:
                cch = cleaned[idx]
                if cch == "\\":
                    if idx + 1 >= length:
                        raise ValueError(f"'{label}' ends with a dangling escape backslash.")
                    idx += 2
                    continue
                if cch == "]" and idx > char_class_start + 1:
                    idx += 1
                    closed_bracket = True
                    break
                idx += 1
            if not closed_bracket:
                raise ValueError(f"'{label}' has unclosed brackets or parentheses.")
            _apply_atom(
                saved_prev_unbounded=saved_prev,
                atom_ends_unbounded=False,
                atom_nullable=False,
                is_dot=False,
                is_group=False,
                closed_frame=None,
            )
            continue

        if ch == "(":
            started_after_unbounded = prev_was_unbounded
            if idx + 1 < length and cleaned[idx + 1] == "?":
                if idx + 2 >= length:
                    raise ValueError(f"'{label}' has an incomplete group extension.")
                ext = cleaned[idx + 2]
                if ext in ("=", "!", "("):
                    raise ValueError(f"'{label}' must not use lookahead or conditional groups.")
                if ext == "<":
                    if idx + 3 < length and cleaned[idx + 3] in ("=", "!"):
                        raise ValueError(f"'{label}' must not use lookbehind groups.")
                    raise ValueError(f"'{label}' contains an unsupported group modifier '(?<'")
                if ext == "P":
                    if idx + 3 < length and cleaned[idx + 3] == "=":
                        raise ValueError(f"'{label}' must not use named backreferences.")
                    if idx + 3 < length and cleaned[idx + 3] == "<":
                        end_name = cleaned.find(">", idx + 4)
                        if end_name == -1:
                            raise ValueError(f"'{label}' has an unclosed named capture group.")
                        frames.append(_RegexFrame(started_after_unbounded=started_after_unbounded))
                        idx = end_name + 1
                        continue
                    raise ValueError(f"'{label}' contains an unsupported '(?P' group extension.")
                if ext == ">":
                    raise ValueError(f"'{label}' must not use atomic groups.")
                if ext == "#":
                    end_comment = cleaned.find(")", idx + 3)
                    if end_comment == -1:
                        raise ValueError(f"'{label}' contains an unclosed comment group.")
                    idx = end_comment + 1
                    continue
                if ext == ":":
                    frames.append(_RegexFrame(started_after_unbounded=started_after_unbounded))
                    idx += 3
                    continue
                raise ValueError(f"'{label}' contains an unsupported group modifier '(?{ext}'.")
            frames.append(_RegexFrame(started_after_unbounded=started_after_unbounded))
            idx += 1
            continue

        if ch == ")":
            if len(frames) == 1:
                raise ValueError(f"'{label}' has an unmatched closing parenthesis.")
            closed = frames.pop()
            closed.any_ends_unbounded = closed.any_ends_unbounded or closed.cur_ends_unbounded
            closed.any_branch_nullable = closed.any_branch_nullable or (not closed.cur_branch_has_non_nullable)
            if closed.has_quantifier:
                frames[-1].has_quantifier = True
            if closed.has_alternation:
                frames[-1].has_alternation = True
            if closed.alt_count > 1:
                branch_product *= closed.alt_count
                if branch_product > _MAX_BOUNDED_BRANCH_PRODUCT:
                    raise ValueError(
                        f"'{label}' exceeds maximum allowed quantifier branching budget "
                        f"({_MAX_BOUNDED_BRANCH_PRODUCT})."
                    )
            idx += 1
            _apply_atom(
                saved_prev_unbounded=closed.started_after_unbounded,
                atom_ends_unbounded=closed.any_ends_unbounded,
                atom_nullable=closed.any_branch_nullable,
                is_dot=False,
                is_group=True,
                closed_frame=closed,
            )
            continue

        if ch == "|":
            cur = frames[-1]
            cur.has_alternation = True
            cur.alt_count += 1
            cur.any_ends_unbounded = cur.any_ends_unbounded or cur.cur_ends_unbounded
            cur.any_branch_nullable = cur.any_branch_nullable or (not cur.cur_branch_has_non_nullable)
            cur.cur_ends_unbounded = False
            cur.cur_branch_has_non_nullable = False
            prev_was_unbounded = cur.started_after_unbounded
            idx += 1
            continue

        if ch in ("+", "*", "?", "{"):
            is_quant, _repeats, _min_v, _max_v, _end_i = _consume_quantifier(cleaned, idx)
            if is_quant:
                raise ValueError(f"'{label}' has an unexpected dangling quantifier '{ch}'.")

        saved_prev = prev_was_unbounded
        is_dot = ch == "."
        idx += 1
        _apply_atom(
            saved_prev_unbounded=saved_prev,
            atom_ends_unbounded=False,
            atom_nullable=False,
            is_dot=is_dot,
            is_group=False,
            closed_frame=None,
        )

    if len(frames) != 1:
        raise ValueError(f"'{label}' has unclosed brackets or parentheses.")

    has_top_level_alternation = frames[0].alt_count > 1
    anchored = (cleaned.startswith("^") or cleaned.startswith(r"\A")) and not has_top_level_alternation
    max_unbounded = _MAX_UNBOUNDED_ANCHORED if anchored else _MAX_UNBOUNDED_UNANCHORED
    if unbounded_count > max_unbounded:
        raise ValueError(
            f"'{label}' exceeds maximum allowed unbounded quantifiers ({max_unbounded} "
            f"for {'start-anchored' if anchored else 'unanchored'} regex)."
        )
    has_quadratic_factor = unbounded_count >= 2 or (not anchored and unbounded_count >= 1)
    if has_quadratic_factor and branch_product > _MAX_QUADRATIC_BRANCH_PRODUCT:
        raise ValueError(
            f"'{label}' combines unbounded quantifiers with excessive branching "
            f"(budget {_MAX_QUADRATIC_BRANCH_PRODUCT}) which risks polynomial ReDoS backtracking."
        )

    try:
        re.compile(cleaned, re.IGNORECASE)
    except re.error as exc:
        raise ValueError(f"Invalid '{label}' regular expression: {exc}") from exc
    return cleaned


def compile_safe_regex(pattern: str | None, *, label: str = "regex") -> re.Pattern[str] | None:
    """Validate and compile a ReDoS-safe case-insensitive regex pattern, or return None if unset."""
    validated = validate_safe_regex(pattern, label=label)
    if validated is None:
        return None
    return re.compile(validated, re.IGNORECASE)


def truncate_error_message(message: str) -> str:
    """Truncate error messages to fit bounded job storage."""
    if len(message) <= _MAX_ERROR_MESSAGE_LEN:
        return message
    return message[: _MAX_ERROR_MESSAGE_LEN - 3] + "..."


def _escape_ilike(pattern: str) -> str:
    return pattern.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


@dataclass(frozen=True, slots=True)
class ServerSettingsRecord:
    """Immutable view of the singleton server_settings row."""

    id: int
    enable_embeddings: bool
    default_history_depth: int
    default_max_snapshots: int
    default_poll_interval_seconds: int
    public_api_url: str | None
    default_rate_limit_rpm: int
    presigned_redirect_enabled: bool
    presigned_ttl_seconds: int
    updated_at: datetime
    portal_enabled: bool = False


@dataclass(frozen=True, slots=True)
class RepoPollStateRecord:
    """Immutable view of worker-indexer's per-repository polling state (repo_poll_state table)."""

    repo_id: int
    last_polled_at: datetime | None = None
    last_remote_sha: str | None = None
    branch_heads: dict[str, str] = field(default_factory=dict)
    poll_failure_count: int = 0
    next_poll_at: datetime | None = None
    updated_at: datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class ForgeCredentialRecord:
    """Immutable view of a reusable forge_credentials profile row (zero raw tokens or PEMs)."""

    id: int
    name: str
    forge: DiscoveryForgeKind
    auth_kind: CredentialAuthKind
    api_base_url: str | None = None
    token_env: str | None = None
    github_app_id: int | None = None
    github_app_installation_id: int | None = None
    github_app_private_key_env: str | None = None
    github_app_private_key_file: str | None = None
    created_at: datetime = field(default_factory=_utc_now)
    updated_at: datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class ForgeCredentialUpsertInput:
    """Input DTO for creating a reusable forge_credentials profile row."""

    name: str
    forge: DiscoveryForgeKind
    auth_kind: CredentialAuthKind
    api_base_url: str | None = None
    token_env: str | None = None
    github_app_id: int | None = None
    github_app_installation_id: int | None = None
    github_app_private_key_env: str | None = None
    github_app_private_key_file: str | None = None


@dataclass(frozen=True, slots=True)
class RepoRecord:
    """Immutable view of a registered repository row (with optional joined poll-state fields)."""

    id: int
    forge: ForgeKind
    slug: str
    default_branch: str
    clone_url: str | None
    token_env: str | None
    webhook_secret_env: str | None
    enabled: bool
    index_enabled: bool
    history_depth: int | None
    max_snapshots: int | None
    poll_interval_seconds: int | None
    tracked_branches: tuple[str, ...] = ()
    last_polled_at: datetime | None = None
    last_remote_sha: str | None = None
    branch_heads: dict[str, str] = field(default_factory=dict)
    poll_failure_count: int = 0
    next_poll_at: datetime | None = None
    discovery_source_id: int | None = None
    created_at: datetime = field(default_factory=_utc_now)
    updated_at: datetime = field(default_factory=_utc_now)
    portal_enabled: bool | None = None
    github_app_id: int | None = None
    github_app_installation_id: int | None = None
    github_app_private_key_env: str | None = None
    github_app_private_key_file: str | None = None
    credential_profile_id: int | None = None

    def __post_init__(self) -> None:
        if not self.tracked_branches:
            object.__setattr__(self, "tracked_branches", (self.default_branch or "main",))


@dataclass(frozen=True, slots=True)
class RepoUpsertInput:
    """Input DTO for single or bulk repository upserts."""

    forge: ForgeKind
    slug: str
    default_branch: str = "main"
    tracked_branches: tuple[str, ...] | None = None
    clone_url: str | None = None
    token_env: str | None = None
    webhook_secret_env: str | None = None
    enabled: bool = True
    index_enabled: bool = True
    history_depth: int | None = None
    max_snapshots: int | None = None
    poll_interval_seconds: int | None = None
    discovery_source_id: int | None = None
    portal_enabled: bool | None = None
    github_app_id: int | None = None
    github_app_installation_id: int | None = None
    github_app_private_key_env: str | None = None
    github_app_private_key_file: str | None = None
    credential_profile_id: int | None = None
    update_auth: bool = True


@dataclass(frozen=True, slots=True)
class DiscoverySourceRecord:
    """Immutable view of a discovery_sources row configuring org/group auto-discovery."""

    id: int
    forge: DiscoveryForgeKind
    org_or_group: str
    api_base_url: str | None = None
    token_env: str | None = None
    webhook_secret_env: str | None = None
    require_eidos_dir: bool = True
    topic_filter: tuple[str, ...] = ()
    include_regex: str | None = None
    exclude_regex: str | None = None
    default_index_enabled: bool = True
    auto_provision_webhook: bool = False
    sync_interval_seconds: int = 3600
    enabled: bool = True
    last_synced_at: datetime | None = None
    last_error: str | None = None
    last_discovered_count: int = 0
    last_registered_count: int = 0
    last_disabled_count: int = 0
    sync_requested_at: datetime | None = None
    next_sync_at: datetime | None = None
    sync_failure_count: int = 0
    created_at: datetime = field(default_factory=_utc_now)
    updated_at: datetime = field(default_factory=_utc_now)
    credential_profile_id: int | None = None
    webhook_token_env: str | None = None


@dataclass(frozen=True, slots=True)
class DiscoverySourceUpsertInput:
    """Input DTO for creating a discovery_sources configuration row."""

    forge: DiscoveryForgeKind
    org_or_group: str
    api_base_url: str | None = None
    token_env: str | None = None
    webhook_secret_env: str | None = None
    require_eidos_dir: bool = True
    topic_filter: tuple[str, ...] = ()
    include_regex: str | None = None
    exclude_regex: str | None = None
    default_index_enabled: bool = True
    auto_provision_webhook: bool = False
    sync_interval_seconds: int = 3600
    enabled: bool = True
    credential_profile_id: int | None = None
    webhook_token_env: str | None = None


@dataclass(frozen=True, slots=True)
class SnapshotCreate:
    """Input DTO for committing an immutable snapshot artifact."""

    repo_id: int
    commit_sha: str
    branch: str
    schema_version: str
    embedding_schema_version: str
    uncompressed_sha256: str
    uncompressed_bytes: int
    zstd_object_key: str
    zstd_sha256: str
    zstd_bytes: int
    gzip_object_key: str
    gzip_sha256: str
    gzip_bytes: int
    has_embeddings: bool = False
    embedding_warning: str | None = None
    portal_prefix: str | None = None
    portal_built_at: datetime | None = None
    portal_warning: str | None = None
    build_duration_ms: int = 0
    built_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class SnapshotRecord:
    """Immutable view of a published snapshot row."""

    id: int
    repo_id: int
    commit_sha: str
    branch: str
    schema_version: str
    embedding_schema_version: str
    uncompressed_sha256: str
    uncompressed_bytes: int
    zstd_object_key: str
    zstd_sha256: str
    zstd_bytes: int
    gzip_object_key: str
    gzip_sha256: str
    gzip_bytes: int
    has_embeddings: bool
    embedding_warning: str | None
    is_latest: bool
    built_at: datetime
    build_duration_ms: int
    portal_prefix: str | None = None
    portal_built_at: datetime | None = None
    portal_warning: str | None = None


@dataclass(frozen=True, slots=True)
class IndexJobRecord:
    """Immutable view of a PostgreSQL index_jobs row."""

    id: int
    repo_id: int
    requested_sha: str | None
    branch: str
    trigger_source: TriggerSource
    status: JobStatus
    priority: int
    attempts: int
    max_attempts: int
    run_after: datetime
    worker_id: str | None
    lease_expires_at: datetime | None
    started_at: datetime | None
    finished_at: datetime | None
    snapshot_id: int | None
    error_message: str | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class ApiTokenRecord:
    """Immutable view of an api_tokens row joined with its scoped repo_ids."""

    id: int
    name: str
    token_prefix: str
    token_hash: str
    role: TokenRole
    scope_mode: TokenScopeMode
    repo_ids: tuple[int, ...] = ()
    rate_limit_rpm: int | None = None
    expires_at: datetime | None = None
    revoked_at: datetime | None = None
    last_used_at: datetime | None = None
    created_by: str = "admin"
    created_at: datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class AuditEventRecord:
    """Immutable view of an audit_events row."""

    id: int
    actor: str
    action: str
    target_type: str
    target_id: str
    details: dict[str, Any]
    created_at: datetime


@dataclass(frozen=True, slots=True)
class QueueStats:
    """Aggregated counts for /v1/admin/overview and Prometheus metrics."""

    repos_total: int
    repos_enabled: int
    snapshots_total: int
    active_tokens: int
    jobs_queued: int
    jobs_running: int
    jobs_succeeded: int
    jobs_failed: int
    jobs_cancelled: int


def _settings_model_to_record(model: Any) -> ServerSettingsRecord:
    return ServerSettingsRecord(
        id=int(_field(model, "id", 1)),
        enable_embeddings=bool(_field(model, "enable_embeddings", True)),
        default_history_depth=int(_field(model, "default_history_depth", 500)),
        default_max_snapshots=int(_field(model, "default_max_snapshots", 5)),
        default_poll_interval_seconds=int(_field(model, "default_poll_interval_seconds", 300)),
        public_api_url=_field(model, "public_api_url"),
        default_rate_limit_rpm=int(_field(model, "default_rate_limit_rpm", 120)),
        presigned_redirect_enabled=bool(_field(model, "presigned_redirect_enabled", False)),
        presigned_ttl_seconds=int(_field(model, "presigned_ttl_seconds", 300)),
        updated_at=ensure_utc(_field(model, "updated_at")) or _utc_now(),
        portal_enabled=bool(_field(model, "portal_enabled", False)),
    )


def _normalize_branch_heads_map(raw: Any) -> dict[str, str]:
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, str] = {}
    for k, v in raw.items():
        if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip():
            out[k.strip()] = v.strip().lower()
    return out


def _normalize_tracked_branches_tuple(raw: Any, default_branch: str) -> tuple[str, ...]:
    fallback = (default_branch,) if default_branch else ("main",)
    if not isinstance(raw, (list, tuple)):
        return fallback
    deduped: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if isinstance(item, str):
            cleaned = item.strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                deduped.append(cleaned)
    return tuple(deduped) if deduped else fallback


def _poll_state_model_to_record(model: Any) -> RepoPollStateRecord:
    return RepoPollStateRecord(
        repo_id=int(_field(model, "repo_id")),
        last_polled_at=ensure_utc(_field(model, "last_polled_at")),
        last_remote_sha=_field(model, "last_remote_sha"),
        branch_heads=_normalize_branch_heads_map(_field(model, "branch_heads")),
        poll_failure_count=int(_field(model, "poll_failure_count", 0)),
        next_poll_at=ensure_utc(_field(model, "next_poll_at")),
        updated_at=ensure_utc(_field(model, "updated_at")) or _utc_now(),
    )


def _forge_credential_model_to_record(model: Any) -> ForgeCredentialRecord:
    raw_id = _field(model, "id")
    assert raw_id is not None
    raw_app_id = _field(model, "github_app_id")
    raw_inst_id = _field(model, "github_app_installation_id")
    return ForgeCredentialRecord(
        id=int(raw_id),
        name=str(_field(model, "name")),
        forge=validate_credential_forge(str(_field(model, "forge"))),
        auth_kind=validate_credential_auth_kind(str(_field(model, "auth_kind"))),
        api_base_url=_field(model, "api_base_url"),
        token_env=_field(model, "token_env"),
        github_app_id=int(raw_app_id) if raw_app_id is not None else None,
        github_app_installation_id=int(raw_inst_id) if raw_inst_id is not None else None,
        github_app_private_key_env=_field(model, "github_app_private_key_env"),
        github_app_private_key_file=_field(model, "github_app_private_key_file"),
        created_at=ensure_utc(_field(model, "created_at")) or _utc_now(),
        updated_at=ensure_utc(_field(model, "updated_at")) or _utc_now(),
    )


def _repo_model_to_record(model: Any, *, poll_state: RepoPollStateRecord | None = None) -> RepoRecord:
    raw_id = _field(model, "id")
    assert raw_id is not None
    default_branch = str(_field(model, "default_branch", "main")).strip() or "main"
    tracked_branches = _normalize_tracked_branches_tuple(_field(model, "tracked_branches"), default_branch)
    last_polled_at = (
        poll_state.last_polled_at if poll_state is not None else ensure_utc(_field(model, "last_polled_at"))
    )
    last_remote_sha = poll_state.last_remote_sha if poll_state is not None else _field(model, "last_remote_sha")
    branch_heads = (
        dict(poll_state.branch_heads)
        if poll_state is not None
        else _normalize_branch_heads_map(_field(model, "branch_heads"))
    )
    poll_failure_count = (
        poll_state.poll_failure_count if poll_state is not None else int(_field(model, "poll_failure_count", 0) or 0)
    )
    next_poll_at = poll_state.next_poll_at if poll_state is not None else ensure_utc(_field(model, "next_poll_at"))
    raw_portal_enabled = _field(model, "portal_enabled")
    raw_cred_id = _field(model, "credential_profile_id")
    return RepoRecord(
        id=int(raw_id),
        forge=cast(ForgeKind, _field(model, "forge")),
        slug=str(_field(model, "slug")),
        default_branch=default_branch,
        tracked_branches=tracked_branches,
        clone_url=_field(model, "clone_url"),
        token_env=_field(model, "token_env"),
        webhook_secret_env=_field(model, "webhook_secret_env"),
        enabled=bool(_field(model, "enabled", True)),
        index_enabled=bool(_field(model, "index_enabled", True)),
        history_depth=_field(model, "history_depth"),
        max_snapshots=_field(model, "max_snapshots"),
        poll_interval_seconds=_field(model, "poll_interval_seconds"),
        last_polled_at=last_polled_at,
        last_remote_sha=last_remote_sha,
        branch_heads=branch_heads,
        poll_failure_count=poll_failure_count,
        next_poll_at=next_poll_at,
        discovery_source_id=(
            int(_field(model, "discovery_source_id")) if _field(model, "discovery_source_id") is not None else None
        ),
        created_at=ensure_utc(_field(model, "created_at")) or _utc_now(),
        updated_at=ensure_utc(_field(model, "updated_at")) or _utc_now(),
        portal_enabled=None if raw_portal_enabled is None else bool(raw_portal_enabled),
        github_app_id=(int(_field(model, "github_app_id")) if _field(model, "github_app_id") is not None else None),
        github_app_installation_id=(
            int(_field(model, "github_app_installation_id"))
            if _field(model, "github_app_installation_id") is not None
            else None
        ),
        github_app_private_key_env=_field(model, "github_app_private_key_env"),
        github_app_private_key_file=_field(model, "github_app_private_key_file"),
        credential_profile_id=int(raw_cred_id) if raw_cred_id is not None else None,
    )


def _discovery_source_model_to_record(model: Any) -> DiscoverySourceRecord:
    raw_id = _field(model, "id")
    assert raw_id is not None
    raw_topics = _field(model, "topic_filter")
    if isinstance(raw_topics, (list, tuple)):
        topics = tuple(str(t).strip().lower() for t in raw_topics if str(t).strip())
    else:
        topics = ()
    raw_cred_id = _field(model, "credential_profile_id")
    return DiscoverySourceRecord(
        id=int(raw_id),
        forge=cast(DiscoveryForgeKind, _field(model, "forge")),
        org_or_group=str(_field(model, "org_or_group")),
        api_base_url=_field(model, "api_base_url"),
        token_env=_field(model, "token_env"),
        webhook_secret_env=_field(model, "webhook_secret_env"),
        require_eidos_dir=bool(_field(model, "require_eidos_dir", True)),
        topic_filter=topics,
        include_regex=_field(model, "include_regex"),
        exclude_regex=_field(model, "exclude_regex"),
        default_index_enabled=bool(_field(model, "default_index_enabled", True)),
        auto_provision_webhook=bool(_field(model, "auto_provision_webhook", False)),
        sync_interval_seconds=int(_field(model, "sync_interval_seconds", 3600)),
        enabled=bool(_field(model, "enabled", True)),
        last_synced_at=ensure_utc(_field(model, "last_synced_at")),
        last_error=_field(model, "last_error"),
        last_discovered_count=int(_field(model, "last_discovered_count", 0) or 0),
        last_registered_count=int(_field(model, "last_registered_count", 0) or 0),
        last_disabled_count=int(_field(model, "last_disabled_count", 0) or 0),
        sync_requested_at=ensure_utc(_field(model, "sync_requested_at")),
        next_sync_at=ensure_utc(_field(model, "next_sync_at")),
        sync_failure_count=int(_field(model, "sync_failure_count", 0) or 0),
        created_at=ensure_utc(_field(model, "created_at")) or _utc_now(),
        updated_at=ensure_utc(_field(model, "updated_at")) or _utc_now(),
        credential_profile_id=int(raw_cred_id) if raw_cred_id is not None else None,
        webhook_token_env=_field(model, "webhook_token_env"),
    )


def _snapshot_model_to_record(model: Any) -> SnapshotRecord:
    raw_id = _field(model, "id")
    assert raw_id is not None
    return SnapshotRecord(
        id=int(raw_id),
        repo_id=int(_field(model, "repo_id")),
        commit_sha=str(_field(model, "commit_sha")),
        branch=str(_field(model, "branch")),
        schema_version=str(_field(model, "schema_version")),
        embedding_schema_version=str(_field(model, "embedding_schema_version", "")),
        uncompressed_sha256=str(_field(model, "uncompressed_sha256")),
        uncompressed_bytes=int(_field(model, "uncompressed_bytes")),
        zstd_object_key=str(_field(model, "zstd_object_key")),
        zstd_sha256=str(_field(model, "zstd_sha256")),
        zstd_bytes=int(_field(model, "zstd_bytes")),
        gzip_object_key=str(_field(model, "gzip_object_key")),
        gzip_sha256=str(_field(model, "gzip_sha256")),
        gzip_bytes=int(_field(model, "gzip_bytes")),
        has_embeddings=bool(_field(model, "has_embeddings", False)),
        embedding_warning=_field(model, "embedding_warning"),
        is_latest=bool(_field(model, "is_latest", False)),
        built_at=ensure_utc(_field(model, "built_at")) or _utc_now(),
        build_duration_ms=int(_field(model, "build_duration_ms", 0)),
        portal_prefix=_field(model, "portal_prefix"),
        portal_built_at=ensure_utc(_field(model, "portal_built_at")),
        portal_warning=_field(model, "portal_warning"),
    )


def _job_model_to_record(model: Any) -> IndexJobRecord:
    raw_id = _field(model, "id")
    assert raw_id is not None
    return IndexJobRecord(
        id=int(raw_id),
        repo_id=int(_field(model, "repo_id")),
        requested_sha=_field(model, "requested_sha"),
        branch=str(_field(model, "branch", "main")),
        trigger_source=cast(TriggerSource, _field(model, "trigger_source")),
        status=cast(JobStatus, _field(model, "status", "queued")),
        priority=int(_field(model, "priority", 100)),
        attempts=int(_field(model, "attempts", 0)),
        max_attempts=int(_field(model, "max_attempts", 3)),
        run_after=ensure_utc(_field(model, "run_after")) or _utc_now(),
        worker_id=_field(model, "worker_id"),
        lease_expires_at=ensure_utc(_field(model, "lease_expires_at")),
        started_at=ensure_utc(_field(model, "started_at")),
        finished_at=ensure_utc(_field(model, "finished_at")),
        snapshot_id=_field(model, "snapshot_id"),
        error_message=_field(model, "error_message"),
        created_at=ensure_utc(_field(model, "created_at")) or _utc_now(),
        updated_at=ensure_utc(_field(model, "updated_at")) or _utc_now(),
    )


def _token_model_to_record(model: Any, repo_ids: tuple[int, ...]) -> ApiTokenRecord:
    raw_id = _field(model, "id")
    assert raw_id is not None
    return ApiTokenRecord(
        id=int(raw_id),
        name=str(_field(model, "name")),
        token_prefix=str(_field(model, "token_prefix")),
        token_hash=str(_field(model, "token_hash")),
        role=cast(TokenRole, _field(model, "role")),
        scope_mode=cast(TokenScopeMode, _field(model, "scope_mode", "all_repos")),
        repo_ids=tuple(sorted(set(repo_ids))),
        rate_limit_rpm=_field(model, "rate_limit_rpm"),
        expires_at=ensure_utc(_field(model, "expires_at")),
        revoked_at=ensure_utc(_field(model, "revoked_at")),
        last_used_at=ensure_utc(_field(model, "last_used_at")),
        created_by=str(_field(model, "created_by", "admin")),
        created_at=ensure_utc(_field(model, "created_at")) or _utc_now(),
    )


def _audit_model_to_record(model: Any) -> AuditEventRecord:
    raw_id = _field(model, "id")
    assert raw_id is not None
    raw_details = _field(model, "details")
    return AuditEventRecord(
        id=int(raw_id),
        actor=str(_field(model, "actor")),
        action=str(_field(model, "action")),
        target_type=str(_field(model, "target_type")),
        target_id=str(_field(model, "target_id")),
        details=dict(raw_details) if isinstance(raw_details, Mapping) else {},
        created_at=ensure_utc(_field(model, "created_at")) or _utc_now(),
    )


__all__ = [
    "DISCOVERY_LEADER_LOCK_KEY",
    "MAX_DISCOVERY_REGEX_LEN",
    "MAX_DISCOVERY_REGEX_TARGET_LEN",
    "MAX_DISCOVERY_TOPICS",
    "POLLER_LEADER_LOCK_KEY",
    "VALID_CREDENTIAL_AUTH_KINDS",
    "VALID_CREDENTIAL_FORGES",
    "VALID_DISCOVERY_FORGES",
    "VALID_FORGES",
    "VALID_JOB_STATUSES",
    "VALID_TOKEN_ROLES",
    "VALID_TOKEN_SCOPE_MODES",
    "VALID_TRIGGER_SOURCES",
    "ApiTokenRecord",
    "AuditEventRecord",
    "CredentialAuthKind",
    "CredentialInUseError",
    "DiscoveryForgeKind",
    "DiscoverySourceRecord",
    "DiscoverySourceUpsertInput",
    "ForgeCredentialRecord",
    "ForgeCredentialUpsertInput",
    "ForgeKind",
    "IndexJobRecord",
    "JobStateConflictError",
    "JobStatus",
    "QueueStats",
    "RepoPollStateRecord",
    "RepoRecord",
    "RepoUpsertInput",
    "ServerSettingsRecord",
    "SnapshotCreate",
    "SnapshotRecord",
    "TokenRole",
    "TokenScopeMode",
    "TriggerSource",
    "compile_safe_regex",
    "ensure_utc",
    "normalize_repo_slug",
    "truncate_error_message",
    "validate_credential_auth_kind",
    "validate_credential_forge",
    "validate_credential_name",
    "validate_discovery_bounds",
    "validate_discovery_forge",
    "validate_forge",
    "validate_job_status",
    "validate_org_or_group",
    "validate_repo_bounds",
    "validate_safe_regex",
    "validate_server_settings_bounds",
    "validate_token_policy",
    "validate_topic_filter",
    "validate_trigger_source",
]
