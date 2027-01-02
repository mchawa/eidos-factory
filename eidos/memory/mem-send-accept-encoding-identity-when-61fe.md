---
type: agent/memory
id: MEM-SEND-ACCEPT-ENCODING-IDENTITY-WHEN-61FE
title: Send Accept-Encoding identity when checking httpx Content-Length
category: feedback
status: active
summary: "In streaming httpx downloaders that assert bytes_read == Content-Length, send Accept-Encoding: identity and check Content-Length equality only when Content-Encoding is empty or identity."
targets:
  entities:
    - CMP-EMBED-POOL
  paths:
    - apps/svc-embed/src/svc_embed/services/harrier.py
verified_at: "2027-01-02"
verified_commit: d46245d12b4acd3d1c937c599f4d5978f5aa029e
---
# Memory: Send Accept-Encoding identity when checking httpx Content-Length

## Guidance

In streaming httpx downloaders that assert bytes_read == Content-Length, send Accept-Encoding: identity and check Content-Length equality only when Content-Encoding is empty or identity.

## Why

httpx sends Accept-Encoding: gzip, deflate and transparently decompresses iter_bytes(), while Content-Length reports the compressed wire length, causing false truncated-download failures on gzipped JSON/model artifacts (unlike urllib.request).
