"""Stateless async HTTP proxy client forwarding POST /v1/embed and /readyz checks to svc-embed."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

import httpx
import orjson
from pydantic import BaseModel, ConfigDict, ValidationError

from api_index.api.schemas import EmbedResponse
from api_index.config.settings import (
    DEFAULT_EMBED_HEALTH_TIMEOUT_SECONDS,
    DEFAULT_EMBED_PROXY_TIMEOUT_SECONDS,
    parse_positive_float_env,
)
from factory_core.security import redact_secrets

DEFAULT_EMBED_REQUEST_TIMEOUT_SECONDS = DEFAULT_EMBED_PROXY_TIMEOUT_SECONDS

_logger = logging.getLogger(__name__)


class EmbedProxyError(RuntimeError):
    """Error raised when forwarding an embedding request to svc-embed fails."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 503,
        retry_after: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.retry_after = retry_after


class EmbedHealthStatus(BaseModel):
    """Live health and readiness summary reported by svc-embed GET /readyz."""

    model_config = ConfigDict(frozen=True)

    enabled: bool
    configured: bool
    healthy: bool
    ready: bool
    workers_ready: int = 0
    workers_total: int = 0
    model_id: str | None = None
    embedding_dim: int | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump()


def _normalize_base_url(raw: str | None) -> str | None:
    if raw is None:
        return None
    cleaned = raw.strip().rstrip("/")
    if not cleaned:
        return None
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"Invalid EMBED_SERVICE_URL: {raw!r}")
    return cleaned


def _extract_error_message(response: httpx.Response, fallback: str) -> str:
    try:
        body = orjson.loads(response.content)
        if isinstance(body, dict):
            for key in ("error", "detail", "message"):
                val = body.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()[:300]
    except (UnicodeDecodeError, orjson.JSONDecodeError):
        pass
    return fallback


class EmbedProxyClient:
    """Async HTTP client forwarding embedding batches to svc-embed using EMBED_INTERNAL_TOKEN."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        internal_token: str | None = None,
        timeout_seconds: float = DEFAULT_EMBED_REQUEST_TIMEOUT_SECONDS,
        health_timeout_seconds: float = DEFAULT_EMBED_HEALTH_TIMEOUT_SECONDS,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = _normalize_base_url(base_url)
        self._internal_token = (internal_token or "").strip()
        self._timeout_seconds = max(1.0, float(timeout_seconds))
        self._health_timeout_seconds = max(0.5, float(health_timeout_seconds))
        self._http_client = http_client
        self._owned_client: httpx.AsyncClient | None = None
        self._owned_loop: asyncio.AbstractEventLoop | None = None

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> EmbedProxyClient:
        """Build an EmbedProxyClient from EMBED_SERVICE_URL, EMBED_INTERNAL_TOKEN, and EMBED_PROXY_TIMEOUT_SECONDS."""
        source = os.environ if env is None else env
        raw_timeout = source.get("EMBED_PROXY_TIMEOUT_SECONDS")
        if raw_timeout is None or not raw_timeout.strip():
            raw_timeout = source.get("EMBED_REQUEST_TIMEOUT_SECONDS")
        return cls(
            base_url=source.get("EMBED_SERVICE_URL"),
            internal_token=source.get("EMBED_INTERNAL_TOKEN"),
            timeout_seconds=parse_positive_float_env(
                raw_timeout,
                default=DEFAULT_EMBED_REQUEST_TIMEOUT_SECONDS,
                minimum=1.0,
            ),
            health_timeout_seconds=parse_positive_float_env(
                source.get("EMBED_HEALTH_TIMEOUT_SECONDS"),
                default=DEFAULT_EMBED_HEALTH_TIMEOUT_SECONDS,
                minimum=0.5,
            ),
            http_client=http_client,
        )

    @property
    def is_configured(self) -> bool:
        return self._base_url is not None

    @property
    def base_url(self) -> str | None:
        return self._base_url

    @property
    def timeout_seconds(self) -> float:
        return self._timeout_seconds

    def _get_client(self) -> httpx.AsyncClient:
        if self._http_client is not None:
            return self._http_client
        loop = asyncio.get_running_loop()
        if self._owned_client is None or self._owned_client.is_closed or self._owned_loop is not loop:
            self._owned_client = httpx.AsyncClient(
                timeout=self._timeout_seconds,
                follow_redirects=False,
                trust_env=False,
            )
            self._owned_loop = loop
        return self._owned_client

    async def aclose(self) -> None:
        """Close the internally managed httpx AsyncClient if present."""
        if self._owned_client is not None and not self._owned_client.is_closed:
            await self._owned_client.aclose()
        self._owned_client = None
        self._owned_loop = None

    async def embed(self, *, texts: list[str], is_query: bool = False) -> dict[str, Any]:
        """Forward an embedding batch to svc-embed with EMBED_INTERNAL_TOKEN (never a client token)."""
        if not self._base_url:
            raise EmbedProxyError("Embedding service is not configured.", status_code=503)
        if not self._internal_token:
            raise EmbedProxyError("Embedding internal authentication token is not configured.", status_code=503)

        url = f"{self._base_url}/v1/embed"
        headers = {
            "Authorization": f"Bearer {self._internal_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        body = orjson.dumps({"texts": texts, "is_query": is_query})
        client = self._get_client()
        try:
            response = await client.post(
                url,
                headers=headers,
                content=body,
                timeout=self._timeout_seconds,
                follow_redirects=False,
            )
        except httpx.TimeoutException as exc:
            _logger.warning("Embedding service request timed out: %s", redact_secrets(str(exc)))
            raise EmbedProxyError("Embedding service request timed out.", status_code=504) from exc
        except httpx.HTTPError as exc:
            _logger.warning("Embedding service unreachable: %s", redact_secrets(str(exc)))
            raise EmbedProxyError("Embedding service is temporarily unavailable.", status_code=503) from exc

        retry_after = response.headers.get("retry-after")
        if response.status_code == 200:
            try:
                parsed = orjson.loads(response.content)
            except (UnicodeDecodeError, orjson.JSONDecodeError) as exc:
                raise EmbedProxyError("Embedding service returned invalid JSON.", status_code=502) from exc
            if not isinstance(parsed, dict):
                raise EmbedProxyError("Embedding service returned malformed payload.", status_code=502)
            try:
                validated = EmbedResponse.model_validate(parsed)
            except ValidationError as exc:
                raise EmbedProxyError(
                    "Embedding service returned incomplete embedding response.", status_code=502
                ) from exc
            if len(validated.embeddings_b64) != len(texts):
                raise EmbedProxyError("Embedding service returned incomplete embedding response.", status_code=502)
            return validated.model_dump()

        if response.status_code == 503:
            _logger.warning(
                "Embedding service returned HTTP 503: %s",
                redact_secrets(_extract_error_message(response, "unavailable")),
            )
            raise EmbedProxyError(
                "Embedding service is temporarily unavailable.", status_code=503, retry_after=retry_after
            )
        if response.status_code == 504:
            _logger.warning(
                "Embedding service returned HTTP 504: %s",
                redact_secrets(_extract_error_message(response, "timeout")),
            )
            raise EmbedProxyError("Embedding service request timed out.", status_code=504)
        if response.status_code in (400, 413, 422):
            status = 413 if response.status_code == 413 else 400
            msg = _extract_error_message(response, "Invalid embedding request.")
            raise EmbedProxyError(msg, status_code=status)
        if response.status_code in (401, 403):
            _logger.warning("Embedding service rejected internal authentication (HTTP %s).", response.status_code)
            raise EmbedProxyError("Embedding service is temporarily unavailable.", status_code=503)

        _logger.warning(
            "Embedding service returned unexpected HTTP %s: %s",
            response.status_code,
            redact_secrets(_extract_error_message(response, f"HTTP {response.status_code}")),
        )
        raise EmbedProxyError("Embedding service is temporarily unavailable.", status_code=503)

    async def check_health(
        self,
        *,
        embeddings_enabled_setting: bool = True,
        timeout_seconds: float | None = None,
    ) -> EmbedHealthStatus:
        """Query svc-embed GET /readyz non-fatally for /v1/admin/overview and /readyz diagnostics."""
        if not self._base_url:
            return EmbedHealthStatus(
                enabled=embeddings_enabled_setting,
                configured=False,
                healthy=False,
                ready=False,
                error="EMBED_SERVICE_URL is not configured.",
            )
        url = f"{self._base_url}/readyz"
        effective_timeout = (
            self._health_timeout_seconds if timeout_seconds is None else max(0.05, float(timeout_seconds))
        )
        client = self._get_client()
        try:
            response = await client.get(url, timeout=effective_timeout, follow_redirects=False)
        except httpx.HTTPError as exc:
            _logger.warning("svc-embed /readyz health check failed: %s", redact_secrets(str(exc)))
            return EmbedHealthStatus(
                enabled=embeddings_enabled_setting,
                configured=True,
                healthy=False,
                ready=False,
                error="svc-embed unreachable",
            )

        payload: dict[str, Any] = {}
        try:
            parsed = orjson.loads(response.content)
            if isinstance(parsed, dict):
                payload = parsed
        except (UnicodeDecodeError, orjson.JSONDecodeError):
            payload = {}

        upstream_enabled = bool(payload.get("enabled", True))
        workers_ready = payload.get("workers_ready")
        workers_total = payload.get("workers_total")
        model_id = payload.get("model_id")
        embedding_dim = payload.get("embedding_dim")
        upstream_error = payload.get("error")

        healthy = response.status_code == 200
        ready = bool(payload.get("ready", healthy)) and healthy
        error_text: str | None = None
        if isinstance(upstream_error, str) and upstream_error.strip():
            error_text = upstream_error.strip()[:300]
        elif not healthy:
            error_text = f"svc-embed /readyz returned HTTP {response.status_code}"

        return EmbedHealthStatus(
            enabled=embeddings_enabled_setting and upstream_enabled,
            configured=True,
            healthy=healthy,
            ready=ready,
            workers_ready=workers_ready
            if isinstance(workers_ready, int) and not isinstance(workers_ready, bool)
            else 0,
            workers_total=workers_total
            if isinstance(workers_total, int) and not isinstance(workers_total, bool)
            else 0,
            model_id=model_id if isinstance(model_id, str) and model_id.strip() else None,
            embedding_dim=(
                embedding_dim
                if isinstance(embedding_dim, int) and not isinstance(embedding_dim, bool) and embedding_dim > 0
                else None
            ),
            error=error_text,
        )


__all__ = [
    "DEFAULT_EMBED_HEALTH_TIMEOUT_SECONDS",
    "DEFAULT_EMBED_REQUEST_TIMEOUT_SECONDS",
    "EmbedHealthStatus",
    "EmbedProxyClient",
    "EmbedProxyError",
]
