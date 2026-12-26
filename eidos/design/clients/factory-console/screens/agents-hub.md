---
type: design/screen
id: SCR-AGENTS-HUB
title: "Agents, Tools, Providers & Allocations Hub"
status: active
version: "0.1.0"
route: "/agents"
states:
  - name: agents
    description: "Versioned agent profiles table with live utilization bars, mutating-tool warnings on read-only roles, editor sheet, and revision diff/rollback sheet."
  - name: mcps
    description: "HTTP-only MCP server registry (streamable_http/sse), risk badges, env ref names, and revision rollback."
  - name: providers
    description: "Model providers with live lease utilization bars against max_concurrency_ceiling and CRUD form."
  - name: harnesses
    description: "ACP-only harness configuration for Goose and OpenCode."
  - name: allocations
    description: "Priority-ordered Allocation rules table, CRUD form, and interactive Allocation Preview Simulator."
  - name: settings
    description: "PostgreSQL 18 global factory settings and repository CRUD."
---
# Screen: Agents, Tools, Providers & Allocations Hub

Central operator management hub (`/agents`) over PostgreSQL 18 configuration APIs (`CTR-FACTORY-CONSOLE-API`). Provides bookmarkable tabs (`agents`, `mcps`, `providers`, `harnesses`, `allocations`, `settings`), live SSE-driven lease utilization bars, HTTP-only MCP allowlist management, Allocation rule simulation, and immutable revision history with key-by-key diff previews and one-click rollback.
