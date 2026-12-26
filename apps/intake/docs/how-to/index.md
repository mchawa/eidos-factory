# `intake` How-to guides

## Run locally

Via the service module or CLI:

```bash
export DATABASE_URL="postgresql://eidos:password@127.0.0.1:5432/eidos_factory"
export FACTORY_API_TOKEN="replace-with-random-token"
uv run python -m intake --host 127.0.0.1 --port 8080
# or:
uv run eidos-factory serve-intake --config factory.yaml --host 127.0.0.1 --port 8080
```

## Submit a ticket

```bash
curl -sS -X POST http://127.0.0.1:8080/v1/tickets \
  -H "Authorization: Bearer ${FACTORY_API_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "repo_id": 1,
    "ticket_id": 42,
    "title": "Harden webhook timeout handling",
    "mode": "planned",
    "provider": "anthropic",
    "model": "claude-sonnet-4-6"
  }'
```

## Run the local test suite

```bash
uv run pytest apps/intake/tests
```
