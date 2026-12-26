import { Form, redirect, useActionData, useNavigation } from "react-router";
import { ShieldCheck } from "lucide-react";

import type { Route } from "./+types/login";
import {
  createOperatorSessionCookie,
  getOperatorSession,
  verifyOperatorToken,
} from "~/lib/session.server";

export const meta: Route.MetaFunction = () => [
  { title: "Sign In — Eidos Factory Console" },
  { name: "description", content: "Authenticate to the Eidos Factory Operator Console." },
];

export function safeNextPath(raw: string | null): string {
  if (!raw || !raw.startsWith("/") || raw.startsWith("//")) {
    return "/";
  }
  if (raw.includes("\\") || /[\x00-\x1f\x7f]/.test(raw)) {
    return "/";
  }
  try {
    const parsed = new URL(raw, "http://console.invalid");
    if (parsed.origin !== "http://console.invalid") {
      return "/";
    }
    if (!parsed.pathname.startsWith("/") || parsed.pathname.startsWith("//")) {
      return "/";
    }
    const lowerPath = parsed.pathname.toLowerCase();
    if (lowerPath.startsWith("/login") || lowerPath.startsWith("/logout")) {
      return "/";
    }
    return `${parsed.pathname}${parsed.search}${parsed.hash}`;
  } catch {
    return "/";
  }
}

export async function loader({ request }: Route.LoaderArgs) {
  const existing = await getOperatorSession(request);
  const url = new URL(request.url);
  const next = safeNextPath(url.searchParams.get("next"));
  if (existing) {
    throw redirect(next);
  }
  return {
    next,
    tokenConfigured: Boolean((process.env.FACTORY_API_TOKEN || "").trim()),
  };
}

export async function action({ request }: Route.ActionArgs) {
  const formData = await request.formData();
  const actor = String(formData.get("actor") || "").trim() || "console-operator";
  const token = String(formData.get("token") || "");
  const next = safeNextPath(String(formData.get("next") || "/"));

  if (!verifyOperatorToken(token)) {
    return Response.json(
      { error: "Invalid operator token or FACTORY_API_TOKEN is not configured." },
      { status: 401 },
    );
  }

  let setCookie: string;
  try {
    setCookie = await createOperatorSessionCookie(actor);
  } catch (err) {
    return Response.json(
      { error: err instanceof Error ? err.message : "Session signing secret is misconfigured." },
      { status: 500 },
    );
  }
  return redirect(next, {
    headers: {
      "Set-Cookie": setCookie,
    },
  });
}

export default function LoginPage({ loaderData }: Route.ComponentProps) {
  const actionData = useActionData<{ error?: string }>();
  const navigation = useNavigation();
  const submitting = navigation.state === "submitting";

  return (
    <main className="login-page">
      <section className="login-card" aria-labelledby="login-heading">
        <div className="brand-header" style={{ padding: 0, border: 0, margin: 0 }}>
          <div className="brand-mark">EF</div>
          <div>
            <h1 id="login-heading" className="brand-title" style={{ margin: 0, fontSize: "17px" }}>
              Eidos Factory Console
            </h1>
            <div className="brand-sub">Control-Plane Operator Sign In</div>
          </div>
        </div>

        <p style={{ margin: 0, fontSize: "13px", color: "var(--ink-secondary)" }}>
          Authenticate with your control-plane <code className="mono">FACTORY_API_TOKEN</code>. Your token is verified
          strictly server-side and exchanged for a signed <code className="mono">HttpOnly</code> cookie.
        </p>

        {!loaderData.tokenConfigured && (
          <div className="banner banner-danger" role="alert">
            <span>
              <strong>Fail-Closed:</strong> <code>FACTORY_API_TOKEN</code> is unset on the console server.
            </span>
          </div>
        )}

        {actionData?.error && (
          <div className="banner banner-danger" role="alert" id="login-error">
            <span>{actionData.error}</span>
          </div>
        )}

        <Form method="post" className="form-grid" id="operator-login-form">
          <input type="hidden" name="next" value={loaderData.next} />
          <div className="field">
            <label htmlFor="login-actor">Operator Handle (recorded in audit_events)</label>
            <input
              id="login-actor"
              name="actor"
              type="text"
              className="input input-mono"
              placeholder="e.g. marwan@ops"
              defaultValue="factory-operator"
              autoComplete="username"
              required
            />
          </div>
          <div className="field">
            <label htmlFor="login-token">Control-Plane Bearer Token</label>
            <input
              id="login-token"
              name="token"
              type="password"
              className="input input-mono"
              placeholder="FACTORY_API_TOKEN"
              autoComplete="current-password"
              required
            />
          </div>
          <button
            id="login-submit"
            type="submit"
            className="btn btn-primary"
            disabled={submitting || !loaderData.tokenConfigured}
          >
            <ShieldCheck size={16} />
            {submitting ? "Verifying session..." : "Open Control Tower"}
          </button>
        </Form>
      </section>
    </main>
  );
}
