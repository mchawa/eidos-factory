---
type: agent/memory
id: MEM-PYTHON-3-14-RUFF-PEP-758-FASTYAML-RS-872A
title: "Python 3.14 ruff PEP 758, fastyaml-rs, and orjson gotchas"
category: project
status: active
summary: Keep ruff target-version=py313 for eidos-ai <3.14 AST parsing; filter fast_yaml.lint on duplicate-key; reject non-finite floats before orjson.dumps.
targets:
  entities:
    - CMP-FACTORY-CONFIG-LOADER
    - CMP-GATEKEEPER-CONTRACT-HASH
  paths:
    - pyproject.toml
    - src/eidos_factory/config/loader.py
    - src/eidos_factory/gatekeeper/contract_hash.py
verified_at: "2026-12-25"
verified_commit: 47e5c933878c117d8351c0a14f35f7e560f56dbd
---
# Memory: Python 3.14 ruff PEP 758, fastyaml-rs, and orjson gotchas

## Guidance

1. Keep [tool.ruff] target-version = "py313" even on Python 3.14 so ruff format keeps parenthesized except (A, B): (avoids PEP 758 SyntaxError in eidos-ai running on Python \<3.14). 2) fastyaml-rs follows YAML 1.2.2 (yes/no/on/off are strings); fast_yaml.safe_load silently accepts duplicate keys, so run fast_yaml.lint.lint and reject only diag.code == "duplicate-key" (truthy/key-ordering warnings are non-fatal). 3) orjson.dumps emits raw UTF-8 (not ensure_ascii=True), encodes NaN/Infinity as null, and rejects non-str dict keys and >64-bit ints.

## Why

During DLT-2026-005, ruff format py314 stripped except parens and crashed eidos drift on Python 3.12; adversarial audit also flagged orjson NaN/Inf->null and non-ASCII hash differences.
