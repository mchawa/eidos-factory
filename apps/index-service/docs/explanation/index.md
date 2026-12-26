# `index-service` Explanation

## Subprocess isolation

Every call invokes `eidos` directly via `argv` (`shell=False`) with:

- An allowlisted environment (`PATH`, `HOME`, `TMPDIR`, `LANG`, `TERM`) so `FACTORY_API_TOKEN`, DB DSNs, and forge tokens never leak into CLI subprocesses.
- Strict token and path validation rejecting leading `-`, glob metacharacters, commas, newlines, null bytes, and `..` traversal outside `repo_path`.
- An `asyncio.Semaphore` limiting concurrent CLI queries and a hard subprocess timeout that kills runaway processes (`504`).

## Writable checkout note

Although HTTP endpoints are strictly read-only, the container mount at `/repo` must be writable because the `eidos` CLI opens `eidos/.cache/index.db` in SQLite WAL mode.
