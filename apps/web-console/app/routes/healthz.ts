/**
 * Liveness endpoint for Kubernetes / Docker Compose healthchecks.
 * Always returns HTTP 200 without depending on upstream api-index or PostgreSQL reachability.
 */
export function loader() {
  return Response.json(
    { status: "ok", service: "eidos-factory-web-console" },
    { status: 200 },
  );
}
