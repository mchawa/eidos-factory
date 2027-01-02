"""Pydantic v2 HTTP request and response schemas for svc-embed (CTR-SVC-EMBED)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from svc_embed.config.settings import (
    DEFAULT_EMBED_BACKEND,
    DEFAULT_MAX_EMBED_BATCH_SIZE,
    DEFAULT_MAX_EMBED_TEXT_CHARS,
    EmbedBackendType,
)


class HealthResponse(BaseModel):
    """Unauthenticated GET /healthz liveness payload."""

    model_config = ConfigDict(frozen=True)

    status: Literal["ok"] = "ok"
    service: str
    version: str


class ReadyResponse(BaseModel):
    """Unauthenticated GET /readyz readiness payload."""

    model_config = ConfigDict(frozen=True)

    status: Literal["ready", "not_ready"]
    service: str
    backend: EmbedBackendType = DEFAULT_EMBED_BACKEND
    enabled: bool
    ready: bool
    workers_ready: int = Field(ge=0)
    workers_total: int = Field(ge=1)
    queue_depth: int = Field(ge=0)
    model_id: str | None = None
    embedding_dim: int | None = None


class EmbedRequest(BaseModel):
    """Strict Pydantic v2 POST /v1/embed request payload."""

    model_config = ConfigDict(frozen=True, strict=True)

    texts: list[str] = Field(min_length=1, max_length=DEFAULT_MAX_EMBED_BATCH_SIZE)
    is_query: bool = False

    @field_validator("texts")
    @classmethod
    def _validate_text_lengths(cls, value: list[str]) -> list[str]:
        for idx, item in enumerate(value):
            if len(item) > DEFAULT_MAX_EMBED_TEXT_CHARS:
                raise ValueError(f"'texts[{idx}]' exceeds maximum length of {DEFAULT_MAX_EMBED_TEXT_CHARS} characters.")
        return value


class EmbedResponse(BaseModel):
    """POST /v1/embed response payload carrying float32 base64 embedding vectors."""

    model_config = ConfigDict(frozen=True)

    model_id: str
    embedding_dim: int = Field(ge=1)
    embeddings_b64: list[str]


__all__ = [
    "EmbedRequest",
    "EmbedResponse",
    "HealthResponse",
    "ReadyResponse",
]
