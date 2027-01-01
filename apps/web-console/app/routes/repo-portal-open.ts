import { type LoaderFunctionArgs, redirect } from "react-router";

import { ApiIndexError, createApiIndexClient, rethrowIfAuthError } from "~/lib/api.server";
import { requireAdminSession } from "~/lib/session.server";
import { parseIntStrict } from "~/lib/validation";

/**
 * Reject non-GET/HEAD requests routed by React Router to `action()` with defensive 405 headers.
 */
export async function action(): Promise<Response> {
  return new Response("Method not allowed.", {
    status: 405,
    headers: {
      "Content-Type": "text/plain; charset=utf-8",
      "Cache-Control": "no-store",
      "Referrer-Policy": "no-referrer",
      "X-Content-Type-Options": "nosniff",
      Allow: "GET, HEAD",
    },
  });
}

/**
 * Authenticated launcher route (`GET /repos/:repoId/portal`).
 * Exchanges the operator's admin session for a short-lived HMAC-signed capability ticket
 * (zero API tokens in URLs) and redirects 302 to the cookie-free `/portal/:ticket/` proxy.
 */
export async function loader({ request, params }: LoaderFunctionArgs): Promise<Response> {
  const session = requireAdminSession(request);
  const repoId = parseIntStrict(params.repoId, { min: 1 });
  if (repoId === null) {
    return new Response("Invalid repository ID.", {
      status: 400,
      headers: {
        "Content-Type": "text/plain; charset=utf-8",
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
      },
    });
  }

  const client = createApiIndexClient({
    apiToken: session.token,
    actor: session.actor,
  });

  try {
    const ticket = await client.createPortalTicket(repoId);
    return redirect(`/portal/${encodeURIComponent(ticket.ticket)}/`, {
      status: 302,
      headers: {
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
      },
    });
  } catch (err) {
    rethrowIfAuthError(err, request);
    const status = err instanceof ApiIndexError ? err.status : 503;
    const message =
      err instanceof ApiIndexError ? err.message : "Unable to open repository portal.";
    return new Response(message, {
      status,
      headers: {
        "Content-Type": "text/plain; charset=utf-8",
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
      },
    });
  }
}
