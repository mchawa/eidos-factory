---
type: tech/component
id: CMP-SCHEDULER-SPEC-ALLOCATOR
title: "Centralized Spec ID Allocator"
container: CNT-FACTORY-SCHEDULER
status: active
source_path: "src/eidos_factory/scheduler/spec_allocator.py"
domain: DOM-ORCHESTRATION
---
# Component: Centralized Spec ID Allocator

## Responsibility
Allocates globally unique `DLT-YYYY-NNN` and `EXP-YYYY-NNN` identifiers centrally via `FactoryStateStore` so isolated sandboxes branching from the same `main` never collide.

## Public Surface
- `SpecIdAllocator`
