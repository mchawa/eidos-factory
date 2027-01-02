import { type LoaderFunctionArgs, redirect } from "react-router";

import { ApiIndexError, createApiIndexClient, rethrowIfAuthError } from "~/lib/api.server";
import { requireAdminSession } from "~/lib/session.server";
import {
  hasControlChars,
  parseIntStrict,
  stripAsciiSpaces,
  validateBranchName,
  validateSnapshotSha,
} from "~/lib/validation";

const DEFENSIVE_HEADERS = {
  "Content-Type": "text/plain; charset=utf-8",
  "Cache-Control": "no-store",
  "Referrer-Policy": "no-referrer",
  "X-Content-Type-Options": "nosniff",
} as const;

/**
 * Reject non-GET/HEAD requests routed by React Router to `action()` with defensive 405 headers.
 */
export async function action(): Promise<Response> {
  return new Response("Method not allowed.", {
    status: 405,
    headers: {
      ...DEFENSIVE_HEADERS,
      Allow: "GET, HEAD",
    },
  });
}

/**
 * Authenticated launcher route (`GET /repos/:repoId/portal?branch=...&sha=...`).
 * Exchanges the operator's admin session for a short-lived HMAC-signed capability ticket
 * (zero API tokens in URLs) and redirects 302 to the cookie-free `/portal/:ticket/` proxy.
 */
export async function loader({ request, params }: LoaderFunctionArgs): Promise<Response> {
  if (request.method !== "GET" && request.method !== "HEAD") {
    return new Response("Method not allowed.", {
      status: 405,
      headers: {
        ...DEFENSIVE_HEADERS,
        Allow: "GET, HEAD",
      },
    });
  }

  const session = requireAdminSession(request, process.env, Date.now(), "/");
  const repoId = parseIntStrict(params.repoId, { min: 1 });
  if (repoId === null) {
    return new Response("Invalid repository ID.", {
      status: 400,
      headers: DEFENSIVE_HEADERS,
    });
  }

  let parsedUrl: URL;
  try {
    parsedUrl = new URL(request.url);
  } catch {
    return new Response("Invalid portal request URL.", {
      status: 400,
      headers: DEFENSIVE_HEADERS,
    });
  }

  const rawBranch = parsedUrl.searchParams.get("branch");
  let branch: string | undefined;
  if (rawBranch !== null) {
    if (hasControlChars(rawBranch)) {
      return new Response("Branch name contains disallowed Git ref characters.", {
        status: 400,
        headers: DEFENSIVE_HEADERS,
      });
    }
    const strippedBranch = stripAsciiSpaces(rawBranch);
    if (strippedBranch) {
      const branchRes = validateBranchName(strippedBranch);
      if (!branchRes.ok) {
        return new Response(branchRes.error, {
          status: 400,
          headers: DEFENSIVE_HEADERS,
        });
      }
      branch = branchRes.value;
    }
  }

  const rawSha = parsedUrl.searchParams.get("sha");
  let sha: string | undefined;
  if (rawSha !== null) {
    const shaRes = validateSnapshotSha(rawSha);
    if (!shaRes.ok) {
      return new Response(shaRes.error, {
        status: 400,
        headers: DEFENSIVE_HEADERS,
      });
    }
    sha = shaRes.value ?? undefined;
  }

  const client = createApiIndexClient({
    apiToken: session.token,
    actor: session.actor,
  });

  try {
    const ticket = await client.createPortalTicket(repoId, {
      ...(branch ? { branch } : {}),
      ...(sha ? { sha } : {}),
    });
    return redirect(`/portal/${encodeURIComponent(ticket.ticket)}/`, {
      status: 302,
      headers: {
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
      },
    });
  } catch (err) {
    rethrowIfAuthError(err, request, process.env, "/");
    const status = err instanceof ApiIndexError ? err.status : 503;
    const message =
      err instanceof ApiIndexError ? err.message : "Unable to open repository portal.";
    return new Response(message, {
      status,
      headers: DEFENSIVE_HEADERS,
    });
  }
}
