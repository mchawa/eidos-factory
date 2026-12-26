import type { Route } from "./+types/api.allocations.preview";
import { ConsoleApiError, createConsoleApiClient } from "~/lib/api.server";
import { getOperatorSession } from "~/lib/session.server";
import type { TicketMode } from "~/lib/types";
import { parseIntStrict } from "~/lib/validation";

const VALID_MODES = new Set<TicketMode>(["planned", "direct", "exploration"]);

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
  const rawMode = String(body.mode || "planned") as TicketMode;
  if (!VALID_MODES.has(rawMode)) {
    return Response.json({ error: "mode must be planned, direct, or exploration." }, { status: 400 });
  }
  const repoId =
    body.repo_id === null || body.repo_id === undefined || body.repo_id === ""
      ? null
      : parseIntStrict(body.repo_id, { min: 1, max: 1_000_000 });
  if (body.repo_id !== null && body.repo_id !== undefined && body.repo_id !== "" && repoId === null) {
    return Response.json({ error: "repo_id must be a positive integer." }, { status: 400 });
  }
  const domainTag = typeof body.domain_tag === "string" && body.domain_tag.trim() ? body.domain_tag.trim() : null;
  const labels = Array.isArray(body.labels)
    ? body.labels.map((v) => String(v).trim()).filter(Boolean)
    : [];

  const client = createConsoleApiClient({ actor: session.actor });
  try {
    const data = await client.previewAllocation({
      repo_id: repoId,
      mode: rawMode,
      domain_tag: domainTag,
      labels,
    });
    return Response.json(data);
  } catch (err) {
    if (err instanceof ConsoleApiError) {
      return Response.json({ error: err.message }, { status: err.status });
    }
    return Response.json({ error: "Allocation preview failed." }, { status: 502 });
  }
}
