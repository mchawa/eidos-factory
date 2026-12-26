import type { Route } from "./+types/api.blast-radius";
import { ConsoleApiError, createConsoleApiClient } from "~/lib/api.server";
import { getOperatorSession } from "~/lib/session.server";
import { parseIntStrict } from "~/lib/validation";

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
  if (!target) {
    return Response.json({ error: "Provide a file path or Eidos entity ID." }, { status: 400 });
  }
  const depth = parseIntStrict(body.depth, { min: 1, max: 5, defaultValue: 2 });
  if (depth === null) {
    return Response.json({ error: "depth must be an integer between 1 and 5." }, { status: 400 });
  }
  const repoId = parseIntStrict(body.repo_id, { min: 1, max: 1_000_000, defaultValue: 1 });
  if (repoId === null) {
    return Response.json({ error: "repo_id must be a positive integer." }, { status: 400 });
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
