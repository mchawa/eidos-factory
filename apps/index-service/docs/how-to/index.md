# `index-service` How-to guides

## Run locally

```bash
export FACTORY_API_TOKEN="replace-with-random-token"
uv run python -m index_service --repo . --host 127.0.0.1 --port 8081
# or:
uv run eidos-factory serve-index --repo . --host 127.0.0.1 --port 8081
```

## Query governance context and blast radius

```bash
curl -sS -X POST http://127.0.0.1:8081/v1/context \
  -H "Authorization: Bearer ${FACTORY_API_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{"files": ["apps/intake/src/intake/api/app.py"], "tier": "guardrails"}'

curl -sS -X POST http://127.0.0.1:8081/v1/blast-radius \
  -H "Authorization: Bearer ${FACTORY_API_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{"target": "CNT-FACTORY-INTAKE", "depth": 2}'
```

## Run the local test suite

```bash
uv run pytest apps/index-service/tests
```
