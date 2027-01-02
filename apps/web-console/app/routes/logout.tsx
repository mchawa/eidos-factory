import { redirect } from "react-router";

import type { Route } from "./+types/logout";
import { assertSameOriginMutation, clearSessionCookies } from "~/lib/session.server";

/**
 * POST-only same-origin logout endpoint to prevent GET and cross-origin logout CSRF.
 * Clears both `__Host-` and legacy session cookie names with Expires=Thu, 01 Jan 1970 00:00:00 GMT.
 */
export async function action({ request }: Route.ActionArgs) {
  if (request.method.toUpperCase() !== "POST") {
    return new Response("Method Not Allowed", {
      status: 405,
      headers: { Allow: "POST", "Cache-Control": "no-store" },
    });
  }
  assertSameOriginMutation(request);
  const headers = new Headers({ "Cache-Control": "no-store" });
  for (const cookie of clearSessionCookies()) {
    headers.append("Set-Cookie", cookie);
  }
  return redirect("/login", { headers });
}

export async function loader() {
  return new Response("Method Not Allowed", {
    status: 405,
    headers: { Allow: "POST", "Cache-Control": "no-store" },
  });
}
