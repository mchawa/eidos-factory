---
type: tech/component
id: CMP-SCHEDULER-SPEC-ALLOCATOR
title: "Centralized Spec ID Allocator"
container: CNT-FACTORY-SCHEDULER
status: active
source_path: "packages/factory-core/src/eidos_factory/scheduler/spec_allocator.py"
domain: DOM-ORCHESTRATION
---
# Component: Centralized Spec ID Allocator

## Responsibility
Allocates globally unique `DLT-YYYY-NNN` and `EXP-YYYY-NNN` identifiers centrally via `FactoryStateStore` so isolated sandboxes branching from the same `main` never collide, and provides `seed_from_existing_specs` to scan active and `archive/` specs and monotonically advance brownfield repository sequences via `advance_spec_seq`.

## Public Surface
- `SpecIdAllocator`
