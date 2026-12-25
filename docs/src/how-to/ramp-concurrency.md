# Evaluate Readiness & Ramp Concurrency

Use these commands before stepping concurrency up along the Phase 4 ramp ladder (`5 -> 25 -> 100 -> 500 -> 1,000`). See [Scaling & Rollout](../explanation/scaling.md) for the rationale behind the 4 core readiness metrics.

## 1. Inspect Worker Task-Queue Topology

Verify per-provider task-queue routing and secret-collision guards without connecting to Temporal, PostgreSQL, or Docker:

```bash
uv run eidos-factory serve-worker --config factory.yaml --dry-run
```

## 2. Evaluate Readiness Metrics

Pass a JSON array of `TicketMetricSample` objects to `metrics`:

```bash
uv run eidos-factory metrics \
  --input samples.json \
  --current-concurrency 5 \
  --json
```

Pass `--fail-on-rollback` in automated checks to exit with code `2` when the evaluator recommends rolling back concurrency (exit `0` on valid evaluation, `1` on missing or invalid input).

See [`CTR-FACTORY-CLI`](https://github.com/mchawa/eidos-factory/blob/main/eidos/architecture/contracts/factory-cli.md) for all flags (`--min-samples`, `--min-merge-rate`, `--fail-on-rollback`).
