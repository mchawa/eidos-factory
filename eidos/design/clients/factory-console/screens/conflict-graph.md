---
type: design/screen
id: SCR-CONFLICT-GRAPH
title: "Conflict & Lock Dependency Graph"
status: active
version: "0.1.0"
route: "/locks"
states:
  - name: empty
    description: "No active held or declared delta_locks."
  - name: active
    description: "Interactive SVG contention graph linking held blocker tickets, contested scope_keys, and waiting declared tickets, plus hot-entity rankings and Force Release Locks controls."
---
# Screen: Conflict & Lock Dependency Graph

Visualizes cross-PR `delta_locks` contention across `entity_direct`, `entity_blast_radius`, and `file_path` scopes so operators can immediately diagnose blocked queues and hot architectural contention points.
