# `console-api` How-to guides

## Run locally

```bash
export DATABASE_URL="postgresql://eidos:password@127.0.0.1:5432/eidos_factory"
export FACTORY_API_TOKEN="replace-with-random-token"
uv run python -m console_api --config factory.yaml --host 127.0.0.1 --port 8082
# or:
uv run eidos-factory serve-console-api --config factory.yaml --host 127.0.0.1 --port 8082 \
  --index-service-url http://127.0.0.1:8081
```

## Trip or reset the shared circuit breaker

```bash
curl -sS -X POST http://127.0.0.1:8082/v1/circuit-breaker/trip \
  -H "Authorization: Bearer ${FACTORY_API_TOKEN}" \
  -H "X-Factory-Actor: ops-lead" \
  -H "Content-Type: application/json" \
  -d '{"reason": "Upstream 429 spike"}'

curl -sS -X POST http://127.0.0.1:8082/v1/circuit-breaker/reset \
  -H "Authorization: Bearer ${FACTORY_API_TOKEN}" \
  -H "X-Factory-Actor: ops-lead" \
  -H "Content-Type: application/json" \
  -d '{"reason": "Provider recovered"}'
```

## Run the local test suite

```bash
uv run pytest apps/console-api/tests
```
