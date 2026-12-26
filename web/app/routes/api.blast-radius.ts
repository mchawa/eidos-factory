import type { Route } from "./+types/api.blast-radius";
import { ConsoleApiError, createConsoleApiClient } from "~/lib/api.server";
import { getOperatorSession } from "~/lib/session.server";

export async function action({ request }: Route.ActionArgs) {
  const session = await getOperatorSession(request);
  if (!session) {
    return Response.json({ error: "Unauthorized" }, { status: 401 });
  }
  let rawBody: unknown;
  try {
    rawBody = await request.json();
  } catch {
    return Response.json({ error: "Invalid JSON body." }, { status: 400 });
  }
  if (!rawBody || typeof rawBody !== "object" || Array.isArray(rawBody)) {
    return Response.json({ error: "Request body must be a JSON object." }, { status: 400 });
  }
  const body = rawBody as Record<string, unknown>;

  const target = typeof body.target === "string" ? body.target.trim() : "";
  const depth = typeof body.depth === "number" ? body.depth : 2;
  const repoId = typeof body.repo_id === "number" ? body.repo_id : 1;
  if (!target) {
    return Response.json({ error: "Provide a file path or Eidos entity ID." }, { status: 400 });
  }

  const client = createConsoleApiClient({ actor: session.actor });
  try {
    const data = await client.previewBlastRadius({ target, depth, repo_id: repoId });
    return Response.json(data);
  } catch (err) {
    if (err instanceof ConsoleApiError) {
      return Response.json({ error: err.message }, { status: err.status });
    }
    return Response.json({ error: "Blast-radius preview failed." }, { status: 502 });
  }
}
