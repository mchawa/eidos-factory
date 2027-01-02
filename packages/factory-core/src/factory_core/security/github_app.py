"""Shared GitHub App credential profile validation, secret-file containment, and API URL derivation."""

from __future__ import annotations

import errno
import os
import posixpath
import stat
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from factory_core.security.guards import (
    contains_pem_material,
    validate_clone_url,
    validate_secret_env_ref,
)

DEFAULT_ALLOWED_SECRET_FILE_DIRS: tuple[str, ...] = (
    "/var/run/secrets/eidos-factory",
    "/run/secrets/eidos-factory",
    "/etc/eidos-factory/secrets",
)
INT64_MAX: int = 9_223_372_036_854_775_807
MAX_PRIVATE_KEY_BYTES: int = 64 * 1024
MIN_RSA_KEY_BITS: int = 2048

_FORBIDDEN_ALLOWLIST_ROOTS: frozenset[str] = frozenset(
    {
        "/",
        "/bin",
        "/boot",
        "/dev",
        "/etc",
        "/home",
        "/lib",
        "/lib64",
        "/proc",
        "/root",
        "/run",
        "/sbin",
        "/sys",
        "/tmp",  # noqa: S108
        "/usr",
        "/var",
        "/var/run",
    }
)


@dataclass(frozen=True, slots=True)
class GitHubAppAuthConfig:
    """Non-secret GitHub App credential profile referencing an env var or mounted PEM file."""

    app_id: int
    installation_id: int
    private_key_env: str | None = None
    private_key_file: str | None = None

    def __post_init__(self) -> None:
        if (
            isinstance(self.app_id, bool)
            or not isinstance(self.app_id, int)
            or self.app_id < 1
            or self.app_id > INT64_MAX
        ):
            raise ValueError(f"'github_app_id' must be a positive 64-bit integer (1..{INT64_MAX}).")
        if (
            isinstance(self.installation_id, bool)
            or not isinstance(self.installation_id, int)
            or self.installation_id < 1
            or self.installation_id > INT64_MAX
        ):
            raise ValueError(f"'github_app_installation_id' must be a positive 64-bit integer (1..{INT64_MAX}).")
        env_clean = self.private_key_env.strip() if self.private_key_env else ""
        file_clean = self.private_key_file.strip() if self.private_key_file else ""
        if bool(env_clean) == bool(file_clean):
            raise ValueError("Specify exactly one of 'github_app_private_key_env' or 'github_app_private_key_file'.")
        object.__setattr__(self, "private_key_env", env_clean or None)
        object.__setattr__(self, "private_key_file", file_clean or None)

    @property
    def key_source_kind(self) -> Literal["env", "file"]:
        """Return 'env' when key comes from an environment variable, else 'file'."""
        return "env" if self.private_key_env is not None else "file"

    @property
    def key_ref(self) -> str:
        """Return the env-var name or mounted secret file path (never key contents)."""
        if self.private_key_env is not None:
            return self.private_key_env
        assert self.private_key_file is not None
        return self.private_key_file


def _validate_dir_string(raw_dir: str, *, label: str, reject_system_roots: bool) -> str:
    cleaned = raw_dir.strip()
    if not cleaned:
        raise ValueError(f"{label} directory must not be empty.")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch == "\\" for ch in cleaned):
        raise ValueError(f"{label} directory contains forbidden control characters or backslashes.")
    if "://" in cleaned or contains_pem_material(cleaned):
        raise ValueError(f"{label} must be a local absolute directory path.")
    if not cleaned.startswith("/"):
        raise ValueError(f"{label} directory must be an absolute path: {cleaned!r}")
    if ".." in cleaned.split("/"):
        raise ValueError(f"{label} directory must not contain '..' traversal segments: {cleaned!r}")
    normalized = posixpath.normpath(cleaned)
    if reject_system_roots and normalized in _FORBIDDEN_ALLOWLIST_ROOTS:
        raise ValueError(f"{label} directory '{normalized}' is too broad; specify a dedicated secrets subdirectory.")
    return normalized


def parse_allowed_secret_file_dirs(raw: str | None) -> tuple[str, ...] | None:
    """Parse comma-separated ALLOWED_SECRET_FILE_DIRS into normalized absolute directories, or None if unset."""
    if raw is None or not raw.strip():
        return None
    dirs: list[str] = []
    for part in raw.split(","):
        if not part.strip():
            continue
        normalized = _validate_dir_string(part, label="ALLOWED_SECRET_FILE_DIRS", reject_system_roots=True)
        if normalized not in dirs:
            dirs.append(normalized)
    return tuple(dirs) if dirs else None


def _effective_allowed_dirs(allowed_dirs: Sequence[str | Path] | None) -> tuple[str, ...]:
    if allowed_dirs is None:
        return DEFAULT_ALLOWED_SECRET_FILE_DIRS
    result: list[str] = []
    for entry in allowed_dirs:
        raw = str(entry)
        normalized = _validate_dir_string(raw, label="allowed_secret_file_dirs", reject_system_roots=False)
        if normalized == "/":
            raise ValueError("allowed_secret_file_dirs must not contain '/'.")
        if normalized not in result:
            result.append(normalized)
    if not result:
        raise ValueError("allowed_secret_file_dirs must not be empty.")
    return tuple(result)


def validate_secret_file_ref(
    value: str | None,
    *,
    label: str = "github_app_private_key_file",
    allowed_dirs: Sequence[str | Path] | None = None,
) -> str | None:
    """Validate a mounted secret file path lexically against traversal, PEM content, and allowed mount dirs."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"'{label}' must be a string path to a mounted secret file.")
    cleaned = value.strip()
    if not cleaned:
        return None
    if value != cleaned:
        raise ValueError(f"'{label}' must not have leading or trailing whitespace.")
    if contains_pem_material(cleaned):
        raise ValueError(f"'{label}' must not contain raw private key or PEM material.")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F or ch == "\\" for ch in cleaned):
        raise ValueError(f"'{label}' must not contain whitespace, control characters, or backslashes.")
    if "://" in cleaned:
        raise ValueError(f"'{label}' must be an absolute filesystem path, not a URL.")
    if cleaned.startswith("-"):
        raise ValueError(f"'{label}' must not start with '-'.")
    if not cleaned.startswith("/"):
        raise ValueError(f"'{label}' must be an absolute path inside an allowed secrets mount directory.")
    if cleaned.endswith("/"):
        raise ValueError(f"'{label}' must reference a regular file, not a directory.")

    raw_segments = cleaned.split("/")
    if ".." in raw_segments or raw_segments[-1] in ("", "."):
        raise ValueError(f"'{label}' must not contain '..' traversal segments or end with '.'.")

    normalized = posixpath.normpath(cleaned)
    norm_path = Path(normalized)
    roots = _effective_allowed_dirs(allowed_dirs)
    if not any(norm_path.is_relative_to(Path(root)) and norm_path != Path(root) for root in roots):
        allowed_text = ", ".join(roots)
        raise ValueError(f"'{label}' must reside under an allowed secrets directory ({allowed_text}).")
    return normalized


def validate_github_app_config(
    *,
    forge: str,
    token_env: str | None = None,
    app_id: int | None = None,
    installation_id: int | None = None,
    private_key_env: str | None = None,
    private_key_file: str | None = None,
    allowed_envs: Collection[str] | None = None,
    allowed_secret_file_dirs: Sequence[str | Path] | None = None,
) -> GitHubAppAuthConfig | None:
    """Validate optional GitHub App auth fields against forge, PAT mutual exclusion, PEM rejection, and refs."""
    norm_key_env = private_key_env.strip() if isinstance(private_key_env, str) else private_key_env
    if norm_key_env == "":
        norm_key_env = None
    norm_key_file = private_key_file.strip() if isinstance(private_key_file, str) else private_key_file
    if norm_key_file == "":
        norm_key_file = None

    has_any = any(item is not None for item in (app_id, installation_id, norm_key_env, norm_key_file))
    if not has_any:
        return None

    if forge != "github":
        raise ValueError(f"GitHub App authentication is only supported for forge='github', not {forge!r}.")
    if token_env is not None and token_env.strip():
        raise ValueError("Configure either 'token_env' (PAT) or GitHub App authentication, not both simultaneously.")
    if app_id is None or isinstance(app_id, bool) or not isinstance(app_id, int) or app_id < 1 or app_id > INT64_MAX:
        raise ValueError(
            f"'github_app_id' must be a positive 64-bit integer (1..{INT64_MAX}) when GitHub App authentication is enabled."
        )
    if (
        installation_id is None
        or isinstance(installation_id, bool)
        or not isinstance(installation_id, int)
        or installation_id < 1
        or installation_id > INT64_MAX
    ):
        raise ValueError(
            f"'github_app_installation_id' must be a positive 64-bit integer (1..{INT64_MAX}) when GitHub App authentication is enabled."
        )

    validated_key_env = validate_secret_env_ref(
        private_key_env,
        label="github_app_private_key_env",
        allowed_envs=allowed_envs,
    )
    validated_key_file = validate_secret_file_ref(
        private_key_file,
        label="github_app_private_key_file",
        allowed_dirs=allowed_secret_file_dirs,
    )
    if bool(validated_key_env) == bool(validated_key_file):
        raise ValueError("Specify exactly one of 'github_app_private_key_env' or 'github_app_private_key_file'.")

    return GitHubAppAuthConfig(
        app_id=app_id,
        installation_id=installation_id,
        private_key_env=validated_key_env,
        private_key_file=validated_key_file,
    )


def normalize_pem_text(raw: str, *, source_label: str = "private key") -> str:
    """Normalize PEM line endings and escaped '\\n' newlines while enforcing size and control-char bounds."""
    if "\x00" in raw:
        raise ValueError(f"GitHub App {source_label} contains forbidden null bytes.")
    if len(raw.encode("utf-8")) > MAX_PRIVATE_KEY_BYTES:
        raise ValueError(f"GitHub App {source_label} exceeds maximum allowed size ({MAX_PRIVATE_KEY_BYTES} bytes).")
    normalized = raw.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").strip()
    if "\\n" in normalized and "\n" not in normalized:
        normalized = normalized.replace("\\n", "\n").strip()
    if not normalized:
        raise ValueError(f"GitHub App {source_label} is empty.")
    return normalized


def resolve_pem_secret_env(
    env_var_name: str,
    *,
    host_env: Mapping[str, str] | None = None,
    allowed_envs: Collection[str] | None = None,
) -> str:
    """Validate a PEM env-var reference against denylist/allowlist and return normalized multi-line PEM text."""
    validated = validate_secret_env_ref(
        env_var_name,
        label="github_app_private_key_env",
        allowed_envs=allowed_envs,
    )
    if not validated:
        raise ValueError("GitHub App private key environment variable name must not be empty.")
    source = os.environ if host_env is None else host_env
    raw = source.get(validated, "")
    if not raw or not raw.strip():
        raise KeyError(f"Required GitHub App private key environment variable '{validated}' is not set.")
    return normalize_pem_text(raw, source_label=f"env '{validated}'")


def resolve_secret_file(
    file_path: str,
    *,
    allowed_dirs: Sequence[str | Path] | None = None,
    max_bytes: int = MAX_PRIVATE_KEY_BYTES,
) -> str:
    """Safely read a mounted PEM private key file, permitting kubelet '..data' symlinks within allowed roots."""
    validated = validate_secret_file_ref(
        file_path,
        label="github_app_private_key_file",
        allowed_dirs=allowed_dirs,
    )
    if not validated:
        raise ValueError("GitHub App private key file path must not be empty.")
    roots = _effective_allowed_dirs(allowed_dirs)
    real_roots = [Path(os.path.realpath(root)) for root in roots]
    real_target_str = os.path.realpath(validated)
    real_target = Path(real_target_str)
    if not any(real_target.is_relative_to(root) and real_target != root for root in real_roots):
        raise ValueError("GitHub App private key file resolves outside allowed secrets directories.")

    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(real_target_str, flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError("GitHub App private key file changed during symlink resolution.") from None
        raise OSError(f"Failed to open GitHub App private key file '{validated}': {exc.strerror or exc}") from None

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"GitHub App private key file '{validated}' must be a regular file.")
        if (st.st_mode & 0o002) != 0:
            raise ValueError(f"GitHub App private key file '{validated}' must not be world-writable.")
        if st.st_size <= 0:
            raise ValueError(f"GitHub App private key file '{validated}' is empty.")
        if st.st_size > max_bytes:
            raise ValueError(f"GitHub App private key file '{validated}' exceeds maximum size ({max_bytes} bytes).")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, min(8192, max_bytes + 1 - total))
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(f"GitHub App private key file '{validated}' exceeds maximum size ({max_bytes} bytes).")
            chunks.append(chunk)
    finally:
        os.close(fd)

    try:
        decoded = b"".join(chunks).decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"GitHub App private key file '{validated}' is not valid UTF-8 text.") from None
    return normalize_pem_text(decoded, source_label=f"file '{validated}'")


def url_origin(url: str) -> tuple[str, str, int | None]:
    """Return normalized ``(scheme, hostname_without_trailing_dot, effective_port)`` for origin checks."""
    parsed = urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower().rstrip(".")
    port = parsed.port
    if port is None:
        port = 443 if scheme == "https" else 80 if scheme == "http" else None
    return (scheme, host, port)


def normalize_github_api_base_url(api_base_url: str | None) -> str:
    """Normalize a GitHub REST API or host URL (trailing dots/slashes, github.com, *.ghe.com, and GHES /api/v3)."""
    if api_base_url is None or not api_base_url.strip():
        return "https://api.github.com"
    cleaned = api_base_url.strip().rstrip("/")
    parsed = urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    hostname = (parsed.hostname or "").lower().rstrip(".")
    if not scheme or not hostname:
        raise ValueError(f"Invalid GitHub API base URL: {api_base_url!r}")
    port = parsed.port
    host_part = f"[{hostname}]" if ":" in hostname and not hostname.startswith("[") else hostname
    if port is not None and not ((scheme == "https" and port == 443) or (scheme == "http" and port == 80)):
        host_part = f"{host_part}:{port}"
    norm_path = parsed.path.rstrip("/")
    if scheme == "https" and (port is None or port == 443):
        if hostname == "github.com":
            return "https://api.github.com"
        if hostname == "api.github.com" and not norm_path:
            return "https://api.github.com"
    if hostname.endswith(".ghe.com") and hostname != "ghe.com":
        if hostname.startswith("api."):
            return f"{scheme}://{host_part}{norm_path}"
        if hostname.count(".") == 2 and (not norm_path or norm_path == "/api/v3"):
            return f"{scheme}://api.{host_part}"
    if not norm_path:
        return f"{scheme}://{host_part}/api/v3"
    return f"{scheme}://{host_part}{norm_path}"


def validate_api_base_origin_match(
    *,
    forge: str,
    source_api_base_url: str | None,
    profile_api_base_url: str | None,
) -> None:
    """Reject cross-origin mismatch whenever BOTH source and credential profile specify api_base_url."""
    src_clean = source_api_base_url.strip() if source_api_base_url else ""
    prof_clean = profile_api_base_url.strip() if profile_api_base_url else ""
    if not src_clean or not prof_clean:
        return
    clean_forge = forge.strip().lower()
    if clean_forge == "github":
        src_norm = normalize_github_api_base_url(src_clean)
        prof_norm = normalize_github_api_base_url(prof_clean)
    else:
        src_norm = src_clean.rstrip("/")
        prof_norm = prof_clean.rstrip("/")
    if url_origin(src_norm) != url_origin(prof_norm):
        raise ValueError("Discovery source 'api_base_url' origin does not match credential profile 'api_base_url'.")


def github_api_base_url(
    clone_url: str | None,
    *,
    allow_private_host: bool = False,
    allow_loopback: bool = False,
) -> str:
    """Derive the SSRF-validated GitHub REST API base URL (api.github.com, api.*.ghe.com, or GHES /api/v3)."""
    if clone_url is None or not clone_url.strip():
        return "https://api.github.com"
    validated = validate_clone_url(
        clone_url.strip(),
        forge="github",
        allow_local_paths=False,
        allow_private_host=allow_private_host,
        allow_loopback=allow_loopback,
    )
    parsed = urlsplit(validated)
    hostname = (parsed.hostname or "").lower().rstrip(".")
    scheme = parsed.scheme.lower()
    host_part = f"[{hostname}]" if ":" in hostname and not hostname.startswith("[") else hostname
    port = parsed.port
    if port is not None and not ((scheme == "https" and port == 443) or (scheme == "http" and port == 80)):
        host_part = f"{host_part}:{port}"
    return normalize_github_api_base_url(f"{scheme}://{host_part}")


def validate_forge_credential_profile(
    *,
    forge: str,
    auth_kind: str,
    api_base_url: str | None = None,
    token_env: str | None = None,
    app_id: int | None = None,
    installation_id: int | None = None,
    private_key_env: str | None = None,
    private_key_file: str | None = None,
    allowed_envs: Collection[str] | None = None,
    allowed_secret_file_dirs: Sequence[str | Path] | None = None,
    allow_private_host: bool = False,
    allow_loopback: bool = False,
) -> tuple[str | None, str | None, GitHubAppAuthConfig | None]:
    """Validate a reusable forge_credentials profile and return (api_base_url, token_env, github_app_cfg)."""
    clean_forge = forge.strip().lower()
    if clean_forge not in ("github", "gitlab"):
        raise ValueError(f"Unsupported credential forge {forge!r}; expected 'github' or 'gitlab'.")
    clean_kind = auth_kind.strip().lower()
    if clean_kind not in ("pat", "github_app"):
        raise ValueError(f"Unsupported credential auth_kind {auth_kind!r}; expected 'pat' or 'github_app'.")

    norm_api_base: str | None = None
    if api_base_url is not None and api_base_url.strip():
        try:
            norm_api_base = validate_clone_url(
                api_base_url.strip().rstrip("/"),
                allow_local_paths=False,
                allow_private_host=allow_private_host,
                allow_loopback=allow_loopback,
            )
        except ValueError as exc:
            raise ValueError(str(exc).replace("'clone_url'", "'api_base_url'")) from exc

    norm_token_env = validate_secret_env_ref(token_env, label="token_env", allowed_envs=allowed_envs)
    has_app_fields = any(
        item is not None and (not isinstance(item, str) or bool(item.strip()))
        for item in (app_id, installation_id, private_key_env, private_key_file)
    )

    if clean_kind == "pat":
        if not norm_token_env:
            raise ValueError("'token_env' is required when auth_kind='pat'.")
        if has_app_fields:
            raise ValueError("GitHub App fields must be null when auth_kind='pat'.")
        return norm_api_base, norm_token_env, None

    if clean_forge != "github":
        raise ValueError(f"GitHub App authentication is only supported for forge='github', not {clean_forge!r}.")
    if norm_token_env is not None:
        raise ValueError("'token_env' must be null when auth_kind='github_app'.")
    if not has_app_fields:
        raise ValueError(
            "Specify 'github_app_id', 'github_app_installation_id', and one of 'github_app_private_key_env' "
            "or 'github_app_private_key_file' when auth_kind='github_app'."
        )
    app_cfg = validate_github_app_config(
        forge=clean_forge,
        token_env=None,
        app_id=app_id,
        installation_id=installation_id,
        private_key_env=private_key_env,
        private_key_file=private_key_file,
        allowed_envs=allowed_envs,
        allowed_secret_file_dirs=allowed_secret_file_dirs,
    )
    assert app_cfg is not None
    return norm_api_base, None, app_cfg


def validate_auth_profile_exclusivity(
    *,
    forge: str,
    credential_profile_id: int | None = None,
    credential_profile_forge: str | None = None,
    token_env: str | None = None,
    app_id: int | None = None,
    installation_id: int | None = None,
    private_key_env: str | None = None,
    private_key_file: str | None = None,
) -> None:
    """Enforce mutual exclusivity between credential_profile_id and inline token_env / github_app_* fields."""
    if credential_profile_id is None:
        return
    if (
        isinstance(credential_profile_id, bool)
        or not isinstance(credential_profile_id, int)
        or credential_profile_id < 1
        or credential_profile_id > INT64_MAX
    ):
        raise ValueError(f"'credential_profile_id' must be a positive 64-bit integer (1..{INT64_MAX}).")
    clean_forge = forge.strip().lower()
    if clean_forge not in ("github", "gitlab"):
        raise ValueError(f"Credential profiles are only supported for forge='github' or 'gitlab', not {clean_forge!r}.")
    if credential_profile_forge is not None and credential_profile_forge.strip().lower() != clean_forge:
        raise ValueError(
            f"Credential profile forge '{credential_profile_forge}' does not match target forge '{clean_forge}'."
        )
    has_inline_token = token_env is not None and bool(token_env.strip())
    has_inline_app = any(
        item is not None and (not isinstance(item, str) or bool(item.strip()))
        for item in (app_id, installation_id, private_key_env, private_key_file)
    )
    if has_inline_token or has_inline_app:
        raise ValueError(
            "Configure either 'credential_profile_id' or inline credentials "
            "('token_env' / 'github_app_*'), not both simultaneously."
        )


__all__ = [
    "DEFAULT_ALLOWED_SECRET_FILE_DIRS",
    "INT64_MAX",
    "MAX_PRIVATE_KEY_BYTES",
    "MIN_RSA_KEY_BITS",
    "GitHubAppAuthConfig",
    "github_api_base_url",
    "normalize_github_api_base_url",
    "normalize_pem_text",
    "parse_allowed_secret_file_dirs",
    "resolve_pem_secret_env",
    "resolve_secret_file",
    "url_origin",
    "validate_api_base_origin_match",
    "validate_auth_profile_exclusivity",
    "validate_forge_credential_profile",
    "validate_github_app_config",
    "validate_secret_file_ref",
]
