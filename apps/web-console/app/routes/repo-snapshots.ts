import type { LoaderFunctionArgs } from "react-router";

import { ApiIndexError, createApiIndexClient, rethrowIfAuthError } from "~/lib/api.server";
import { requireAdminSession } from "~/lib/session.server";
import { parseIntStrict, validateBranchName } from "~/lib/validation";

const JSON_SECURITY_HEADERS = {
  "Cache-Control": "no-store",
  "Referrer-Policy": "no-referrer",
  "X-Content-Type-Options": "nosniff",
} as const;

/**
 * Reject non-GET/HEAD requests routed by React Router to `action()` with defensive 405 headers.
 */
export async function action(): Promise<Response> {
  return Response.json(
    { error: "Method not allowed." },
    {
      status: 405,
      headers: {
        ...JSON_SECURITY_HEADERS,
        Allow: "GET, HEAD",
      },
    },
  );
}

/**
 * Authenticated on-demand resource route (`GET /repos/:repoId/snapshots`).
 * Proxies read-only snapshot history from `api-index` `GET /v1/repos/{repo_id}/snapshots`
 * so the `/` repositories table stays fast with zero extra initial loader queries.
 */
export async function loader({ request, params }: LoaderFunctionArgs): Promise<Response> {
  const session = requireAdminSession(request);
  const repoId = parseIntStrict(params.repoId, { min: 1 });
  if (repoId === null) {
    return Response.json(
      { error: "Invalid repository ID." },
      { status: 400, headers: JSON_SECURITY_HEADERS },
    );
  }

  let parsedUrl: URL;
  try {
    parsedUrl = new URL(request.url);
  } catch {
    return Response.json(
      { error: "Invalid snapshots request URL." },
      { status: 400, headers: JSON_SECURITY_HEADERS },
    );
  }

  const rawBranch = parsedUrl.searchParams.get("branch");
  let branch: string | undefined;
  if (rawBranch !== null && rawBranch.trim()) {
    const branchRes = validateBranchName(rawBranch);
    if (!branchRes.ok) {
      return Response.json(
        { error: branchRes.error },
        { status: 400, headers: JSON_SECURITY_HEADERS },
      );
    }
    branch = branchRes.value;
  }

  const rawHasPortal = parsedUrl.searchParams.get("has_portal");
  let hasPortal: boolean | undefined;
  if (rawHasPortal !== null && rawHasPortal.trim()) {
    const lowered = rawHasPortal.trim().toLowerCase();
    if (lowered === "true") {
      hasPortal = true;
    } else if (lowered === "false") {
      hasPortal = false;
    } else {
      return Response.json(
        { error: "Invalid 'has_portal' parameter; expected 'true' or 'false'." },
        { status: 400, headers: JSON_SECURITY_HEADERS },
      );
    }
  }

  const limit = parseIntStrict(parsedUrl.searchParams.get("limit"), {
    min: 1,
    max: 100,
    defaultValue: 25,
  });
  if (limit === null) {
    return Response.json(
      { error: "'limit' must be an integer between 1 and 100." },
      { status: 400, headers: JSON_SECURITY_HEADERS },
    );
  }

  const client = createApiIndexClient({
    apiToken: session.token,
    actor: session.actor,
  });

  try {
    const data = await client.listRepoSnapshots(repoId, {
      ...(branch ? { branch } : {}),
      ...(hasPortal !== undefined ? { has_portal: hasPortal } : {}),
      limit,
    });
    return Response.json(data, {
      status: 200,
      headers: JSON_SECURITY_HEADERS,
    });
  } catch (err) {
    rethrowIfAuthError(err, request);
    const status = err instanceof ApiIndexError ? err.status : 503;
    const message =
      err instanceof ApiIndexError ? err.message : "Unable to load repository snapshots.";
    return Response.json(
      { error: message },
      { status, headers: JSON_SECURITY_HEADERS },
    );
  }
}
