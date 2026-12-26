# `worker` How-to guides

## Inspect resolved queue topology without connecting

```bash
uv run python -m worker --dry-run
# or:
uv run eidos-factory serve-worker --dry-run
```

## Run with Kubernetes sandboxes and PostgreSQL artifacts (dynamic multi-repo mode)

```bash
export DATABASE_URL="postgresql://eidos:password@127.0.0.1:5432/eidos_factory"
export FACTORY_API_TOKEN="replace-with-random-token"
uv run eidos-factory serve-worker \
  --runner k8s \
  --artifact-backend postgres \
  --reviewer-provider openai \
  --reviewer-model gpt-5 \
  --index-service-url http://index-service:8081
```

## Run the local test suite

```bash
uv run pytest apps/worker/tests
```
