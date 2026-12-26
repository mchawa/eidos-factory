---
type: tech/component
id: CMP-WORKFLOW-ARCHIVE
title: "Temporal Delta Archive Workflow"
container: CNT-FACTORY-WORKFLOWS
status: active
source_path: "apps/worker/src/eidos_factory/workflows/archive.py"
domain: DOM-ORCHESTRATION
---
# Component: Temporal Delta Archive Workflow

## Responsibility
Defines `DeltaArchiveWorkflow` to run scheduled `eidos delta archive` maintenance runs and keep `eidos/deltas/` bounded as throughput scales.

## Public Surface
- `DeltaArchiveWorkflow`
- `DeltaArchiveInput`
- `DeltaArchiveResult`
