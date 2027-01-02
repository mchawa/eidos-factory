---
type: tech/component
id: CMP-API-INDEX-AUTH
title: "api-index Scoped SHA-256 Token Auth & Rate Limiter"
container: CNT-API-INDEX
status: active
source_path: "apps/api-index/src/api_index/services/auth.py"
domain: DOM-REMOTE-INDEXING
---
# Component: api-index Scoped SHA-256 Token Auth & Rate Limiter

## Responsibility
Service-owned authentication, repo-scoped authorization, and per-token rate-limiting module inside `CNT-API-INDEX`. Generates prefixed API tokens (`eidos_rk_` / `eidos_ak_`), hashes strictly via SHA-256 (`hash_api_token`), authenticates bootstrap `ADMIN_API_TOKEN` and DB `api_tokens` rows in constant time (`TokenAuthenticator`), enforces `read` | `admin` roles and `all_repos` | `selected_repos` scoping (`AuthenticatedPrincipal`, propagating `expires_at` so portal tickets never outlive the issuing token), debounces `last_used_at` updates via a bounded LRU cache (non-fatal on transient DB errors), raises typed `AuthError` (`401`/`403`), and applies bounded-LRU per-token rate limiting (`TokenRateLimiter`).

## Public Surface
- `ADMIN_TOKEN_PREFIX`
- `BOOTSTRAP_ADMIN_PRINCIPAL_ID`
- `READ_TOKEN_PREFIX`
- `AuthError`
- `AuthenticatedPrincipal`
- `RateLimitDecision`
- `TokenAuthenticator`
- `TokenRateLimiter`
- `extract_bearer_token`
- `generate_api_token`
- `hash_api_token`
- `verify_api_token_hash`
