---
type: tech/contract
id: CTR-FACTORY-CLI
title: "Eidos Factory CLI Contract"
status: active
version: "0.1.0"
container: CNT-FACTORY-CLI
specification_file: "src/eidos_factory/cli.py"
protocol: cli_args
---
# Contract: Eidos Factory CLI Interface

## Command Specifications

### `eidos-factory --version`
Displays the installed `eidos-factory` version and exits with code `0`.

### `eidos-factory info [--json]`
Displays control-plane metadata (`name`, `version`, `config_schema_version`, `spec_approval_mode`) as a Rich table or JSON (`--json`).

### `eidos-factory config validate [PATH] [--json]`
Validates `factory.yaml` (default: `./factory.yaml`) against Open Factory Spec v0.1 and `x-eidos` schema rules, exiting `0` when valid and `1` on syntax, duplicate-key, secret-reference, or schema errors.

### `eidos-factory config show [PATH]`
Parses `factory.yaml` (default: `./factory.yaml`) and prints canonical JSON using Open Factory Spec field aliases (`--help` lists defaults and exit codes).
