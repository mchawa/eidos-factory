# eidos-factory

Open-source (MIT) high-concurrency software factory control plane built around [Eidos](https://github.com/mchawa/eidos) living specifications, declarative SpecDeltas (`DLT-*`), and deterministic drift gates.

> **Status:** Design phase — architecture specification in [`docs/design.md`](docs/design.md).

## Core Principles

- **100% open source (MIT / Apache-2.0)** — no open-core SaaS control planes or vendor lock-in.
- **Zero modifications to `eidos-ai` core** — Eidos stays a deterministic, zero-AI CLI substrate (`DEC-SYS-ZERO-AI-SUBSTRATE` / `POL-ZERO-AI-CALL-DEPENDENCY`).
- **Direct model configuration, no AI gateway** — workers run headless ACP / CLI coding agents with user-supplied provider API keys, governed by orchestrator-side concurrency semaphores, backoff, and hard timeouts.
- **Single-PR Spec Approval (Option 1)** — Planned Mode changes open a Draft PR containing only the `DLT-*` spec (`status: in_review`); after human approval in that PR (bound via a canonical hash check), the builder pushes implementation code, verification passes, and the single PR merges cleanly onto `main`.
- **Designed for 1,000+ parallel issues** — durable workflow orchestration, isolated gVisor sandboxes on Kubernetes, central Postgres work queue & blast-radius conflict locks, brokered Git writes, and batched wave merge queues.

## Documentation

- [Architecture & Design Document](docs/design.md)

## License

Licensed under the [MIT License](LICENSE).
