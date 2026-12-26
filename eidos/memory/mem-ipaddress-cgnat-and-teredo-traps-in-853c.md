---
type: agent/memory
id: MEM-IPADDRESS-CGNAT-AND-TEREDO-TRAPS-IN-853C
title: ipaddress CGNAT and Teredo traps in SSRF guards
category: feedback
status: active
summary: "In Python 3.14 ipaddress, 100.64.0.1 has is_private=False and is_global=False, fec0::1 has is_private=False and is_global=True, and mixed Teredo pairs like 2001:0000:0808:0808:0000:0000:f5ff:fffe mix public+private..."
targets:
  entities:
    - CMP-CORE-CONTRACTS
  paths:
    - packages/factory-core/src/factory_core/contracts/mcp.py
verified_at: "2026-12-26"
verified_commit: 7316df78c603e61a754882df4db0fbf50c28d002
---
# Memory: ipaddress CGNAT and Teredo traps in SSRF guards

## Guidance

In Python 3.14 ipaddress, 100.64.0.1 has is_private=False and is_global=False, fec0::1 has is_private=False and is_global=True, and mixed Teredo pairs like 2001:0000:0808:0808:0000:0000:f5ff:fffe mix public+private embedded IPv4s; use _ip_privacy_flags (any_private blocks public mode, all_private gates allow_private_host http://).

## Why

Single ip.is_private or all() checks allow CGNAT/WireServer/mixed Teredo SSRF bypasses or mistakenly permit http:// to public 6to4 addresses.
