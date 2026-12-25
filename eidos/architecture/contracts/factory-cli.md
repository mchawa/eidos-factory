---
type: tech/contract
id: CTR-FACTORY-CLI
title: "Eidos Factory CLI Contract"
status: active
version: "0.3.0"
container: CNT-FACTORY-CLI
specification_file: "src/eidos_factory/cli.py"
protocol: cli_args
---
# Contract: Eidos Factory CLI Interface

## Command Specifications

### `eidos-factory --version`
Displays the installed `eidos-factory` version and exits with code `0`.

### `eidos-factory info [--json]`
Displays control-plane metadata (`name`, `version`, `config_schema_version`, `default_harness`, `spec_approval_mode`) as a Rich table or JSON (`--json`).

### `eidos-factory config validate [PATH] [--json]`
Validates `factory.yaml` (default: `./factory.yaml`) against Open Factory Spec v0.1 and `x-eidos` schema rules, exiting `0` when valid and `1` on syntax, duplicate-key, secret-reference, or schema errors.

### `eidos-factory config show [PATH]`
Parses `factory.yaml` (default: `./factory.yaml`) and prints canonical JSON using Open Factory Spec field aliases.

### `eidos-factory run [--prompt TEXT] [--prompt-file PATH] [--repo PATH] [--config PATH] [--provider NAME] [--model ID] [--mode cli|acp] [--base-ref REF] [--image IMAGE] [--artifact-dir PATH] [--read-only] [--dry-run] [--json]`
Runs one task using `GooseAdapter` inside `LocalDockerRunner` over an isolated detached clone, checks emitted `patch.diff` paths against `x-eidos.protected_paths`, and writes `patch.diff`, `stdout.log`, `stderr.log`, and `receipt.json`. With `--dry-run`, prints the sanitized Docker argv and forwarded environment variable names without invoking Docker or cloning. Exits `0` when clean and `1` on invalid input/config, non-zero harness exit, timeout, or protected-path violations.

### `eidos-factory spec-hash <DELTA_PATH> [--verify HASH] [--config PATH] [--json]`
Computes or verifies the canonical SHA-256 Option 1 contract hash for a SpecDelta Markdown file using `x-eidos.specApproval.hashSections` (when `--config` is passed) or the default `mutations`/`expect` sections. Exits `0` on success or matching `--verify` hash, and `1` on missing files, malformed frontmatter, invalid config, or hash mismatch.
