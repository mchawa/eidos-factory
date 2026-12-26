"""ACP-only dual-harness coding-agent adapters (Goose + OpenCode)."""

from factory_core.adapters.acp import (
    AcpRunOutcome,
    build_acp_mcp_servers_payload,
    parse_acp_usage,
    run_acp_process,
    select_acp_permission_outcome,
)
from factory_core.adapters.base import (
    AdapterRequest,
    AdapterResult,
    AdapterUsage,
    HarnessAdapter,
    McpServerSpec,
)
from factory_core.adapters.goose import GooseAdapter, parse_goose_usage
from factory_core.adapters.opencode import OpenCodeAdapter
from factory_core.adapters.registry import get_harness_adapter, list_harness_names

__all__ = [
    "AcpRunOutcome",
    "AdapterRequest",
    "AdapterResult",
    "AdapterUsage",
    "GooseAdapter",
    "HarnessAdapter",
    "McpServerSpec",
    "OpenCodeAdapter",
    "build_acp_mcp_servers_payload",
    "get_harness_adapter",
    "list_harness_names",
    "parse_acp_usage",
    "parse_goose_usage",
    "run_acp_process",
    "select_acp_permission_outcome",
]
