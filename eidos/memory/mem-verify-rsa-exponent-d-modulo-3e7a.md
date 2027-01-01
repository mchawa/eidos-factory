---
type: agent/memory
id: MEM-VERIFY-RSA-EXPONENT-D-MODULO-3E7A
title: "Verify RSA exponent d modulo Carmichael lcm(p-1, q-1)"
category: feedback
status: active
summary: "When validating PKCS#1/PKCS#8 RSA private keys in pure Python, check (e * d) % math.lcm(p - 1, q - 1) == 1 instead of Euler's (p - 1) * (q - 1)."
targets:
  entities:
    - CMP-INDEXER-PIPELINE
  paths:
    - apps/worker-indexer/src/worker_indexer/services/github_app.py
verified_at: "2027-01-01"
verified_commit: db145884925d3a95a7ad8b8773f9af3eb4b3dc4b
---
# Memory: Verify RSA exponent d modulo Carmichael lcm(p-1, q-1)

## Guidance

When validating PKCS#1/PKCS#8 RSA private keys in pure Python, check (e * d) % math.lcm(p - 1, q - 1) == 1 instead of Euler's (p - 1) * (q - 1).

## Why

OpenSSL 3 and FIPS 186-4 generate d modulo Carmichael's lambda(n), so valid keys routinely fail the Euler totient check.
