---
type: design/screen
id: SCR-JOBS-QUEUE
title: "Index Job Queue Inspector"
status: active
version: "1.0.0"
route: "/jobs"
states:
  - name: active
    description: "Displays paginated 5-state index_jobs queue (queued, running, succeeded, failed, cancelled) with status/repository filters, attempts, worker_id, lease expiry, expandable error messages, and Retry/Cancel actions."
  - name: empty
    description: "Shows empty state when no indexing jobs match the selected filter."
---
# Screen: Index Job Queue Inspector

Operational job monitoring screen (`/jobs`) backed by `GET /v1/admin/jobs`, `GET /v1/admin/jobs/{job_id}`, `POST /v1/admin/jobs/{job_id}/retry`, and `POST /v1/admin/jobs/{job_id}/cancel`.

## Core Capabilities
- **Status Filtering & Telemetry**: Filters jobs across the 5 canonical states (`queued`, `running`, `succeeded`, `failed`, `cancelled`) and by `repo_id`, displaying trigger source (`webhook`, `poll`, `admin`, `bulk`), requested SHA, branch, attempt count, `worker_id`, lease expiration, and build duration.
- **Error Inspection & Controls**: Expands failure diagnostics for failed jobs, allows one-click **retry** on `failed`/`cancelled` jobs (via coalescing enqueue), and provides confirmed **cancel** actions for `queued`/`running` jobs.
