import { ShieldCheck } from "lucide-react";
import { Form, redirect, useActionData, useNavigation } from "react-router";

import type { Route } from "./+types/login";
import { Alert, AlertDescription } from "~/components/ui/alert";
import { Button } from "~/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader } from "~/components/ui/card";
import { Field, FieldGroup, FieldLabel } from "~/components/ui/field";
import { Input } from "~/components/ui/input";
import { ApiIndexError, createApiIndexClient } from "~/lib/api.server";
import {
  assertSameOriginMutation,
  createSessionCookie,
  isSessionSecretConfigured,
  readAdminSession,
  sanitizeActor,
  SessionConfigError,
} from "~/lib/session.server";
import { MIN_SESSION_SECRET_LENGTH, safeNextPath } from "~/lib/validation";

export { safeNextPath };

export const meta: Route.MetaFunction = ({ loaderData }) => [
  {
    title: loaderData?.secretConfigured === false
      ? "Configuration Required — Eidos Remote Index Console"
      : "Sign In — Eidos Remote Index Console",
  },
  {
    name: "description",
    content: "Authenticate with an admin API token to manage Eidos remote index snapshots and jobs.",
  },
];

export async function loader({ request }: Route.LoaderArgs) {
  const secretConfigured = isSessionSecretConfigured();
  const url = new URL(request.url);
  const next = safeNextPath(url.searchParams.get("next"));

  if (secretConfigured) {
    const existing = readAdminSession(request);
    if (existing) {
      throw redirect(next);
    }
  }

  return {
    next,
    secretConfigured,
  };
}

export async function action({ request }: Route.ActionArgs) {
  if (!isSessionSecretConfigured()) {
    return Response.json(
      {
        error: `CONSOLE_SESSION_SECRET must be configured with at least ${MIN_SESSION_SECRET_LENGTH} characters (fail-closed).`,
      },
      { status: 503, headers: { "Cache-Control": "no-store" } },
    );
  }
  assertSameOriginMutation(request);

  const formData = await request.formData();
  const actor = sanitizeActor(String(formData.get("actor") ?? ""));
  const token = String(formData.get("token") ?? "").trim();
  const next = safeNextPath(String(formData.get("next") ?? "/"));

  if (!token) {
    return Response.json(
      { error: "An admin API token is required." },
      { status: 400, headers: { "Cache-Control": "no-store" } },
    );
  }
  if (/[^\x21-\x7e]/.test(token)) {
    return Response.json(
      { error: "Invalid API token format. Tokens must contain printable ASCII characters only." },
      { status: 400, headers: { "Cache-Control": "no-store" } },
    );
  }

  // Verify credentials directly against api-index /v1/admin/overview before minting session cookie.
  const client = createApiIndexClient({ apiToken: token, actor });
  try {
    await client.getOverview();
  } catch (err) {
    if (err instanceof ApiIndexError && (err.status === 401 || err.status === 403)) {
      return Response.json(
        { error: "Invalid or non-admin API token. Supply ADMIN_API_TOKEN or a DB admin token." },
        { status: 401, headers: { "Cache-Control": "no-store" } },
      );
    }
    const detail = err instanceof Error ? err.message : "API Index server unreachable.";
    return Response.json(
      { error: `Unable to verify token against API Index: ${detail}` },
      { status: 503, headers: { "Cache-Control": "no-store" } },
    );
  }

  let setCookie: string;
  try {
    setCookie = createSessionCookie({ token, actor });
  } catch (err) {
    const msg =
      err instanceof SessionConfigError
        ? err.message
        : "Session encryption secret is misconfigured.";
    return Response.json({ error: msg }, { status: 503, headers: { "Cache-Control": "no-store" } });
  }

  return redirect(next, {
    headers: {
      "Set-Cookie": setCookie,
      "Cache-Control": "no-store",
    },
  });
}

export default function LoginPage({ loaderData }: Route.ComponentProps) {
  const actionData = useActionData<{ error?: string }>();
  const navigation = useNavigation();
  const submitting = navigation.state === "submitting";

  return (
    <main className="grid min-h-screen place-items-center bg-background p-6">
      <Card aria-labelledby="login-heading" className="w-[min(440px,100%)] rounded-lg shadow-sm">
        <CardHeader className="flex-col items-start gap-2.5 border-b-0 px-7 pb-0 pt-7">
          <div className="flex items-center gap-2.5">
            <div
              className="grid size-7 shrink-0 place-items-center rounded-sm bg-primary font-mono text-[13px] font-bold text-primary-foreground"
              aria-hidden="true"
            >
              EF
            </div>
            <div>
              <h1
                id="login-heading"
                className="m-0 text-[17px] font-semibold leading-tight tracking-[-0.01em] text-foreground"
              >
                Eidos Remote Index Console
              </h1>
              <CardDescription className="text-[11px]">
                Multi-Repository Index &amp; Embedding Server
              </CardDescription>
            </div>
          </div>
          <p className="m-0 text-[13px] text-ink-secondary">
            Authenticate with your bootstrap <code className="mono">ADMIN_API_TOKEN</code> or a
            DB-managed <code className="mono">admin</code> API token. Credentials are verified
            server-side and sealed in an AEAD-encrypted{" "}
            <code className="mono">HttpOnly; SameSite=Strict</code> cookie.
          </p>
        </CardHeader>

        <CardContent className="flex flex-col gap-4 px-7 pb-7 pt-4">
          {!loaderData.secretConfigured && (
            <Alert variant="danger" role="alert" id="login-fail-closed-alert">
              <AlertDescription>
                <strong>Fail-Closed:</strong>{" "}
                <code className="mono">CONSOLE_SESSION_SECRET</code> is unset or shorter than{" "}
                {MIN_SESSION_SECRET_LENGTH} characters on the web-console server.
              </AlertDescription>
            </Alert>
          )}

          {actionData?.error && (
            <Alert variant="danger" role="alert" id="login-error">
              <AlertDescription>{actionData.error}</AlertDescription>
            </Alert>
          )}

          <Form method="post" id="operator-login-form" className="flex flex-col gap-3.5">
            <input type="hidden" name="next" value={loaderData.next} />
            <FieldGroup>
              <Field>
                <FieldLabel htmlFor="login-actor">
                  Operator Handle (recorded in audit_events)
                </FieldLabel>
                <Input
                  id="login-actor"
                  name="actor"
                  type="text"
                  className="font-mono text-[12.5px]"
                  placeholder="e.g. ops@acme"
                  defaultValue="console-operator"
                  autoComplete="username"
                  spellCheck={false}
                  required
                />
              </Field>
              <Field>
                <FieldLabel htmlFor="login-token">Admin API Bearer Token</FieldLabel>
                <Input
                  id="login-token"
                  name="token"
                  type="password"
                  className="font-mono text-[12.5px]"
                  placeholder="ADMIN_API_TOKEN or eidos_ak_…"
                  autoComplete="current-password"
                  spellCheck={false}
                  required
                />
              </Field>
            </FieldGroup>
            <Button
              id="login-submit"
              type="submit"
              variant="default"
              disabled={submitting || !loaderData.secretConfigured}
            >
              <ShieldCheck data-icon="inline-start" />
              {submitting ? "Verifying token…" : "Sign In"}
            </Button>
          </Form>
        </CardContent>
      </Card>
    </main>
  );
}
