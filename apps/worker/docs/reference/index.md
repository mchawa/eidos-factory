# `worker` Reference

## Package layout

| Path | Responsibility |
| --- | --- |
| `src/worker/workflows/single_pr.py` | `SinglePRTicketWorkflow` (`planned`, `direct`, `exploration`) and `build_retry_policy` |
| `src/worker/workflows/archive.py` | `DeltaArchiveWorkflow` periodic delta archival |
| `src/worker/workflows/wave_merge.py` | `WaveMergeWorkflow` disjoint wave-bisect merge |
| `src/worker/activities/worker.py` | `FactoryActivities`, `build_workers`, `run_workers` |
| `src/worker/services/executor.py` | `FactoryStageExecutor` (SHA-pinned spec verification, Gatekeeper, review, publish) |
| `src/worker/services/sandboxes.py` | `LocalDockerSandboxRunner`, `KubernetesStageSandboxRunner`, `CliEidosVerifier` |
| `src/worker/services/artifacts.py` | `PatchArtifactStore`, `FilesystemPatchArtifactStore`, `PostgresPatchArtifactStore` |
| `src/worker/services/wave_driver.py` | `GitWaveMergeDriver`, `select_disjoint_wave_tickets`, `run_wave_merge_batch` |
| `src/worker/__main__.py` | `python -m worker` CLI entrypoint |
| `Dockerfile` / `Dockerfile.sandbox` | Control-plane worker image vs. isolated coding-agent sandbox image |
| `tests/` | Localized unit and workflow sandbox tests |

## Registered Temporal names

Defined canonically in `factory_core.contracts.workflows`:

- Workflows: `SinglePRTicketWorkflow`, `DeltaArchiveWorkflow`, `WaveMergeWorkflow`
- Signal: `approve_spec`
