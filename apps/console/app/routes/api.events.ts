import type { Route } from "./+types/api.events";
import { createConsoleApiClient } from "~/lib/api.server";
import { getOperatorSession } from "~/lib/session.server";

export async function loader({ request }: Route.LoaderArgs) {
  const session = await getOperatorSession(request);
  if (!session) {
    return Response.json({ error: "Unauthorized" }, { status: 401 });
  }
  const client = createConsoleApiClient({ actor: session.actor });
  let upstream: Response;
  try {
    upstream = await client.openEventsStream(request.signal);
  } catch {
    return Response.json({ error: "Console API stream unreachable." }, { status: 503 });
  }
  if (!upstream.ok || !upstream.body) {
    await upstream.body?.cancel();
    return Response.json({ error: "Upstream SSE unavailable." }, { status: upstream.status || 502 });
  }
  return new Response(upstream.body, {
    status: 200,
    headers: {
      "Content-Type": "text/event-stream",
      "Cache-Control": "no-cache, no-transform",
      "X-Accel-Buffering": "no",
    },
  });
}
