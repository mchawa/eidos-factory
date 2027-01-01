---
type: agent/memory
id: MEM-USE-DECIMAL-292-0444-FOR-READ-ONLY-AA8C
title: Use decimal 292 (0444) for read-only K8s Secret volume defaultMode
category: feedback
status: active
summary: "K8s Secret volume defaultMode must be decimal 292 (0444), not 0440, so UID 1000 containers can read root:root secret tmpfs mounts and YAML 1.1/1.2 parsers agree."
targets:
  entities:
    - CNT-WORKER-INDEXER
  paths:
    - deploy/k8s/base/worker-indexer.yaml
verified_at: "2027-01-01"
verified_commit: b26dcc5125784f86a6dd5a403048187cf1e74808
---
# Memory: Use decimal 292 (0444) for read-only K8s Secret volume defaultMode

## Why

Kubelet mounts read-only Secret tmpfs volumes owned by root:root (0:0); 0440 fails with EACCES for non-root UID 1000 processes, and leading-zero octal literals differ between YAML 1.1 and YAML 1.2.
