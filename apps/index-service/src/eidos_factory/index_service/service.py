"""Read-only Eidos context and blast-radius index service backed by CLI --json."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import os
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

import orjson
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

ContextTier = Literal["anchor", "guardrails", "deep"]
BlastConfidence = Literal["observed", "derived", "inferred"]

DEFAULT_MAX_INDEX_BODY_BYTES = 256 * 1024
_MAX_CONTEXT_FILES = 200
_VALID_TIERS: frozenset[str] = frozenset({"anchor", "guardrails", "deep"})
_VALID_CONFIDENCE: frozenset[str] = frozenset({"observed", "derived", "inferred"})
_FORBIDDEN_CSV_CHARS = (",", "{", "}", "*", "?", "[", "]", "\x00", "\n", "\r")
_ALLOWLISTED_ENV_KEYS = ("PATH", "HOME", "TMPDIR", "LANG", "TERM")


def _minimal_index_env() -> dict[str, str]:
    """Strip FACTORY_API_TOKEN, forge secrets, and DB DSNs from eidos CLI subprocesses."""
    return {key: os.environ[key] for key in _ALLOWLISTED_ENV_KEYS if key in os.environ}


class IndexServiceError(RuntimeError):
    """Raised when a read-only Eidos index query fails or receives unsafe input."""

    def __init__(self, message: str, *, status_code: int = 400, public_message: str | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.public_message = public_message or message


def _validate_token_safe(value: str, *, label: str) -> str:
    if any(ch in value for ch in _FORBIDDEN_CSV_CHARS):
        raise IndexServiceError(f"Unsafe or empty {label}: '{value}'")
    cleaned = value.strip()
    if not cleaned or cleaned.startswith("-"):
        raise IndexServiceError(f"Unsafe or empty {label}: '{value}'")
    return cleaned


def _validate_repo_relative_path(raw_path: str, *, repo_root: Path | None = None) -> str:
    cleaned = _validate_token_safe(raw_path.replace("\\", "/"), label="file path")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if (
        not cleaned
        or cleaned[0].isspace()
        or cleaned.startswith("-")
        or cleaned.startswith("/")
        or ".." in cleaned.split("/")
    ):
        raise IndexServiceError(f"Unsafe repository-relative file path: '{raw_path}'")
    if repo_root is not None:
        root_resolved = repo_root.resolve()
        candidate = (root_resolved / cleaned).resolve()
        if not candidate.is_relative_to(root_resolved):
            raise IndexServiceError(f"Path escapes repository root: '{raw_path}'")
    return cleaned


def _check_bearer_auth(request: Request, *, token_env: str, host_env: Mapping[str, str] | None) -> bool:
    source = os.environ if host_env is None else host_env
    expected = source.get(token_env, "").strip()
    if not expected:
        return False
    auth = request.headers.get("authorization", "")
    if not auth.startswith("Bearer "):
        return False
    supplied = auth[7:].strip()
    if not supplied:
        return False
    return hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))


async def _read_bounded_json(request: Request, *, max_bytes: int) -> dict[str, Any] | JSONResponse:
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            return JSONResponse({"error": "Request body exceeds maximum size."}, status_code=413)
        chunks.append(chunk)
    try:
        payload = orjson.loads(b"".join(chunks))
    except (UnicodeDecodeError, orjson.JSONDecodeError):
        return JSONResponse({"error": "Request body must be valid JSON."}, status_code=400)
    if not isinstance(payload, dict):
        return JSONResponse({"error": "Request body must be a JSON object."}, status_code=400)
    return payload


class ReadOnlyIndexService:
    """Executes read-only eidos context and blast-radius queries against a repo checkout."""

    def __init__(
        self,
        repo_path: str | Path,
        *,
        eidos_binary: str = "eidos",
        timeout_seconds: int = 30,
        max_concurrent_queries: int = 8,
    ) -> None:
        if timeout_seconds < 1:
            raise ValueError("timeout_seconds must be >= 1.")
        if max_concurrent_queries < 1:
            raise ValueError("max_concurrent_queries must be >= 1.")
        self.repo_path = Path(repo_path)
        self.eidos_binary = eidos_binary
        self.timeout_seconds = timeout_seconds
        self.max_concurrent_queries = max_concurrent_queries
        self._semaphore: asyncio.Semaphore | None = None
        self._semaphore_loop: asyncio.AbstractEventLoop | None = None

    def _get_semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        if self._semaphore is None or self._semaphore_loop is not loop:
            self._semaphore = asyncio.Semaphore(self.max_concurrent_queries)
            self._semaphore_loop = loop
        return self._semaphore

    @staticmethod
    def _parse_cli_output(returncode: int, stdout: str, stderr: str) -> dict[str, Any]:
        if returncode != 0:
            detail = (stderr or stdout).strip()[:300]
            raise IndexServiceError(
                f"Eidos CLI exited {returncode}: {detail}",
                status_code=502,
                public_message="Index query failed.",
            )
        try:
            data = orjson.loads(stdout)
        except orjson.JSONDecodeError as exc:
            raise IndexServiceError(
                "Eidos CLI returned invalid JSON.",
                status_code=502,
                public_message="Index backend returned invalid JSON.",
            ) from exc
        if not isinstance(data, dict):
            raise IndexServiceError(
                "Eidos CLI JSON response must be an object.",
                status_code=502,
                public_message="Index backend returned unexpected JSON.",
            )
        return data

    def _run_eidos_json(self, args: Sequence[str]) -> dict[str, Any]:
        argv = [self.eidos_binary, *args]
        try:
            proc = subprocess.run(
                argv,
                cwd=self.repo_path,
                env=_minimal_index_env(),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                shell=False,
                timeout=self.timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise IndexServiceError(
                f"Eidos CLI timed out after {self.timeout_seconds}s.",
                status_code=504,
                public_message="Index query timed out.",
            ) from exc
        except OSError as exc:
            raise IndexServiceError(
                f"Failed to run Eidos CLI query: {exc}",
                status_code=502,
                public_message="Index backend unavailable.",
            ) from exc
        return self._parse_cli_output(proc.returncode, proc.stdout, proc.stderr)

    async def _arun_eidos_json(self, args: Sequence[str]) -> dict[str, Any]:
        sem = self._get_semaphore()
        async with sem:
            try:
                proc = await asyncio.create_subprocess_exec(
                    self.eidos_binary,
                    *args,
                    cwd=self.repo_path,
                    env=_minimal_index_env(),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
            except OSError as exc:
                raise IndexServiceError(
                    f"Failed to run Eidos CLI query: {exc}",
                    status_code=502,
                    public_message="Index backend unavailable.",
                ) from exc

            try:
                stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=self.timeout_seconds)
            except TimeoutError as exc:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                with contextlib.suppress(Exception):
                    await proc.wait()
                raise IndexServiceError(
                    f"Eidos CLI timed out after {self.timeout_seconds}s.",
                    status_code=504,
                    public_message="Index query timed out.",
                ) from exc
            except asyncio.CancelledError:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                with contextlib.suppress(Exception):
                    await proc.wait()
                raise

            rc = proc.returncode if proc.returncode is not None else 1
            return self._parse_cli_output(
                rc,
                stdout_b.decode("utf-8", errors="replace"),
                stderr_b.decode("utf-8", errors="replace"),
            )

    def _build_context_args(
        self,
        *,
        files: Sequence[str],
        component: str | None,
        components: Sequence[str],
        tier: ContextTier,
    ) -> list[str]:
        if tier not in _VALID_TIERS:
            raise IndexServiceError(f"Invalid context tier: '{tier}'")
        if len(files) > _MAX_CONTEXT_FILES:
            raise IndexServiceError(f"At most {_MAX_CONTEXT_FILES} files may be requested per query.")
        if component is not None and components:
            raise IndexServiceError("Specify either 'component' or 'components', not both.")
        if len(components) > 1:
            raise IndexServiceError("eidos context -c accepts only a single component ID per query.")
        target_component = component if component is not None else (components[0] if components else None)
        if not files and not target_component:
            raise IndexServiceError("Provide at least one file path or a component ID.")
        args = ["context", "--tier", tier, "--json"]
        if files:
            safe_files = [_validate_repo_relative_path(f, repo_root=self.repo_path) for f in files]
            args.extend(["-f", ",".join(safe_files)])
        if target_component is not None:
            safe_component = _validate_token_safe(target_component, label="component ID")
            args.extend(["-c", safe_component])
        return args

    def _build_blast_radius_args(
        self,
        target: str,
        *,
        depth: int,
        min_confidence: BlastConfidence,
    ) -> list[str]:
        if isinstance(depth, bool) or depth < 1 or depth > 3:
            raise IndexServiceError("depth must be between 1 and 3.")
        if min_confidence not in _VALID_CONFIDENCE:
            raise IndexServiceError(f"Invalid min_confidence: '{min_confidence}'")
        safe_target = _validate_token_safe(target, label="blast-radius target")
        if "/" in safe_target or "\\" in safe_target or ".." in safe_target:
            safe_target = _validate_repo_relative_path(safe_target, repo_root=self.repo_path)
        else:
            root_resolved = self.repo_path.resolve()
            if not (root_resolved / safe_target).resolve().is_relative_to(root_resolved):
                raise IndexServiceError(f"Path escapes repository root: '{target}'")
        return [
            "index",
            "blast-radius",
            "--depth",
            str(depth),
            "--min-confidence",
            min_confidence,
            "--json",
            "--",
            safe_target,
        ]

    def get_context(
        self,
        *,
        files: Sequence[str] = (),
        component: str | None = None,
        components: Sequence[str] = (),
        tier: ContextTier = "guardrails",
    ) -> dict[str, Any]:
        """Return a read-only Eidos governance context slice for files or a single entity ID."""
        args = self._build_context_args(files=files, component=component, components=components, tier=tier)
        return self._run_eidos_json(args)

    async def aget_context(
        self,
        *,
        files: Sequence[str] = (),
        component: str | None = None,
        components: Sequence[str] = (),
        tier: ContextTier = "guardrails",
    ) -> dict[str, Any]:
        """Async concurrency-bounded read-only Eidos governance context query."""
        args = self._build_context_args(files=files, component=component, components=components, tier=tier)
        return await self._arun_eidos_json(args)

    def get_blast_radius(
        self,
        target: str,
        *,
        depth: int = 2,
        min_confidence: BlastConfidence = "derived",
    ) -> dict[str, Any]:
        """Return k-hop AST/spec dependents for an entity ID or repo-relative path."""
        args = self._build_blast_radius_args(target, depth=depth, min_confidence=min_confidence)
        return self._run_eidos_json(args)

    async def aget_blast_radius(
        self,
        target: str,
        *,
        depth: int = 2,
        min_confidence: BlastConfidence = "derived",
    ) -> dict[str, Any]:
        """Async concurrency-bounded k-hop AST/spec blast-radius query."""
        args = self._build_blast_radius_args(target, depth=depth, min_confidence=min_confidence)
        return await self._arun_eidos_json(args)


def build_index_http_app(
    service: ReadOnlyIndexService,
    *,
    api_token_env: str = "FACTORY_API_TOKEN",
    max_body_bytes: int = DEFAULT_MAX_INDEX_BODY_BYTES,
    host_env: Mapping[str, str] | None = None,
) -> Starlette:
    """Create the read-only ASGI HTTP server exposing /healthz, /v1/context, and /v1/blast-radius."""
    if max_body_bytes < 1:
        raise ValueError("max_body_bytes must be >= 1.")

    async def healthz(_request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok", "service": "eidos-factory-index"})

    async def context_endpoint(request: Request) -> JSONResponse:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, JSONResponse):
            return payload
        files = payload.get("files", [])
        component = payload.get("component")
        components = payload.get("components", [])
        tier = payload.get("tier", "guardrails")
        if not isinstance(files, list) or not all(isinstance(x, str) for x in files):
            return JSONResponse({"error": "'files' must be a list of strings."}, status_code=400)
        if component is not None and not isinstance(component, str):
            return JSONResponse({"error": "'component' must be a string."}, status_code=400)
        if not isinstance(components, list) or not all(isinstance(x, str) for x in components):
            return JSONResponse({"error": "'components' must be a list of strings."}, status_code=400)
        if not isinstance(tier, str):
            return JSONResponse({"error": "'tier' must be a string."}, status_code=400)
        try:
            result = await service.aget_context(
                files=files,
                component=component,
                components=components,
                tier=tier,  # type: ignore[arg-type]
            )
        except IndexServiceError as exc:
            return JSONResponse({"error": exc.public_message}, status_code=exc.status_code)
        return JSONResponse(result)

    async def blast_radius_endpoint(request: Request) -> JSONResponse:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, JSONResponse):
            return payload
        target = payload.get("target")
        depth = payload.get("depth", 2)
        min_confidence = payload.get("min_confidence", "derived")
        if not isinstance(target, str):
            return JSONResponse({"error": "'target' must be a string."}, status_code=400)
        if isinstance(depth, bool) or not isinstance(depth, int):
            return JSONResponse({"error": "'depth' must be an integer."}, status_code=400)
        if not isinstance(min_confidence, str):
            return JSONResponse({"error": "'min_confidence' must be a string."}, status_code=400)
        try:
            result = await service.aget_blast_radius(
                target,
                depth=depth,
                min_confidence=min_confidence,  # type: ignore[arg-type]
            )
        except IndexServiceError as exc:
            return JSONResponse({"error": exc.public_message}, status_code=exc.status_code)
        return JSONResponse(result)

    return Starlette(
        routes=[
            Route("/healthz", healthz, methods=["GET"]),
            Route("/v1/context", context_endpoint, methods=["POST"]),
            Route("/v1/blast-radius", blast_radius_endpoint, methods=["POST"]),
        ]
    )
