---
type: agent/memory
id: MEM-PYTHON-3-14-RUFF-PEP-758-FASTYAML-RS-872A
title: "Python 3.14 ruff PEP 758, fastyaml-rs, and orjson gotchas"
category: project
status: active
summary: "Keep ruff target-version=py313 for eidos-ai; guard fast_yaml with with_max_alias_bytes(1), single-doc, duplicate-key & merge-key checks; reject non-finite floats before orjson."
targets:
  entities:
    - CMP-FACTORY-CONFIG-LOADER
    - CMP-GATEKEEPER-CONTRACT-HASH
  paths:
    - pyproject.toml
    - packages/factory-core/src/eidos_factory/config/loader.py
    - packages/factory-core/src/eidos_factory/gatekeeper/contract_hash.py
verified_at: "2026-12-25"
verified_commit: 21790ce26b9fb1450b34fa45ddc12bacdb07ed23
---
# Memory: Python 3.14 ruff PEP 758, fastyaml-rs, and orjson gotchas

## Guidance

1. Keep [tool.ruff] target-version = 'py313' even on Python 3.14 so ruff format keeps parenthesized except (A, B): (avoids PEP 758 SyntaxError in eidos-ai on Python \<3.14). 2) fastyaml-rs follows YAML 1.2.2 and silently accepts duplicate keys, anchors/aliases, and merge keys unless guarded: run fast_yaml.lint.Linter(LintConfig().with_max_input_bytes(...).with_max_depth(...).with_max_alias_bytes(1).with_max_documents(1)) filtering diag.code == 'duplicate-key', reject '<<' merge keys and anchors upstream, and parse with fast_yaml.safe_load_all(..., max_depth=..., max_alias_bytes=1, max_documents=1) plus container/node/string-byte tree bounds. 3) orjson.dumps emits raw UTF-8, encodes NaN/Infinity as null, and rejects non-str dict keys and >64-bit ints.

## Why

During DLT-2026-005, ruff format py314 stripped except parens and crashed eidos drift on Python 3.12; during DLT-2026-007, adversarial review also flagged fast_yaml alias-bomb amplification and merge-key duplicate-key bypasses alongside orjson NaN/Inf->null.
