import type { Route } from "./+types/api.revisions";
import { ConsoleApiError, createConsoleApiClient } from "~/lib/api.server";
import { getOperatorSession } from "~/lib/session.server";
import { parseIntStrict } from "~/lib/validation";

export async function loader({ request }: Route.LoaderArgs) {
  const session = await getOperatorSession(request);
  if (!session) {
    return Response.json({ error: "Unauthorized" }, { status: 401 });
  }
  const url = new URL(request.url);
  const kind = url.searchParams.get("kind");
  const entityId = parseIntStrict(url.searchParams.get("id"), { min: 1, max: 1_000_000_000 });
  if ((kind !== "agent" && kind !== "mcp") || entityId === null) {
    return Response.json({ error: "Provide kind=agent|mcp and positive integer id." }, { status: 400 });
  }
  const client = createConsoleApiClient({ actor: session.actor });
  try {
    const data =
      kind === "agent"
        ? await client.listAgentRevisions(entityId)
        : await client.listMcpRevisions(entityId);
    return Response.json(data);
  } catch (err) {
    if (err instanceof ConsoleApiError) {
      return Response.json({ error: err.message }, { status: err.status });
    }
    return Response.json({ error: "Failed to load revisions." }, { status: 502 });
  }
}
