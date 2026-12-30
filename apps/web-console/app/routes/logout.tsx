import { redirect } from "react-router";

import type { Route } from "./+types/logout";
import { clearSessionCookie } from "~/lib/session.server";

/**
 * POST-only logout endpoint to prevent GET-based logout CSRF.
 * Always clears the session cookie with Expires=Thu, 01 Jan 1970 00:00:00 GMT.
 */
export async function action({ request }: Route.ActionArgs) {
  if (request.method.toUpperCase() !== "POST") {
    return new Response("Method Not Allowed", {
      status: 405,
      headers: { Allow: "POST" },
    });
  }
  return redirect("/login", {
    headers: { "Set-Cookie": clearSessionCookie() },
  });
}

export async function loader() {
  return new Response("Method Not Allowed", {
    status: 405,
    headers: { Allow: "POST" },
  });
}
