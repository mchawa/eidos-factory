import { redirect } from "react-router";

import type { Route } from "./+types/logout";
import { destroyOperatorSessionCookie } from "~/lib/session.server";

export async function action({ request }: Route.ActionArgs) {
  const cookie = await destroyOperatorSessionCookie(request);
  return redirect("/login", {
    headers: { "Set-Cookie": cookie },
  });
}

export async function loader() {
  return redirect("/");
}
