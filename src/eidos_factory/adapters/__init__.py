"""Headless ACP and CLI coding-agent harness adapters."""

from eidos_factory.adapters.base import AdapterRequest, AdapterResult, AdapterUsage, HarnessAdapter
from eidos_factory.adapters.goose import GooseAdapter, parse_goose_usage

__all__ = [
    "AdapterRequest",
    "AdapterResult",
    "AdapterUsage",
    "GooseAdapter",
    "HarnessAdapter",
    "parse_goose_usage",
]
