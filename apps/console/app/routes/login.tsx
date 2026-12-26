import { ShieldCheck } from "lucide-react";
import { Form, redirect, useActionData, useNavigation } from "react-router";

import type { Route } from "./+types/login";
import { Alert, AlertDescription } from "~/components/ui/alert";
import { Button } from "~/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader } from "~/components/ui/card";
import { Field, FieldGroup, FieldLabel } from "~/components/ui/field";
import { Input } from "~/components/ui/input";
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
                Eidos Factory Console
              </h1>
              <CardDescription className="text-[11px]">
                Control-Plane Operator Sign In
              </CardDescription>
            </div>
          </div>
          <p className="m-0 text-[13px] text-ink-secondary">
            Authenticate with your control-plane <code className="mono">FACTORY_API_TOKEN</code>.
            Your token is verified strictly server-side and exchanged for a signed{" "}
            <code className="mono">HttpOnly</code> cookie.
          </p>
        </CardHeader>

        <CardContent className="flex flex-col gap-4 px-7 pb-7 pt-4">
          {!loaderData.tokenConfigured && (
            <Alert variant="danger" role="alert">
              <AlertDescription>
                <strong>Fail-Closed:</strong> <code className="mono">FACTORY_API_TOKEN</code> is
                unset on the console server.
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
                  placeholder="e.g. marwan@ops…"
                  defaultValue="factory-operator"
                  autoComplete="username"
                  spellCheck={false}
                  required
                />
              </Field>
              <Field>
                <FieldLabel htmlFor="login-token">Control-Plane Bearer Token</FieldLabel>
                <Input
                  id="login-token"
                  name="token"
                  type="password"
                  className="font-mono text-[12.5px]"
                  placeholder="FACTORY_API_TOKEN…"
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
              disabled={submitting || !loaderData.tokenConfigured}
            >
              <ShieldCheck data-icon="inline-start" />
              {submitting ? "Verifying session…" : "Open Control Tower"}
            </Button>
          </Form>
        </CardContent>
      </Card>
    </main>
  );
}
