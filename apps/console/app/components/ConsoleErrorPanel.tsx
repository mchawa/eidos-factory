import { Link } from "react-router";

import { Button } from "~/components/ui/button";
import { Card, CardContent, CardFooter, CardHeader, CardTitle } from "~/components/ui/card";

export function ConsoleErrorPanel({
  heading,
  details,
  stack,
  useAnchors = false,
}: {
  heading: string;
  details: string;
  stack?: string;
  useAnchors?: boolean;
}) {
  return (
    <Card role="alert" className="mx-auto w-full max-w-[520px]">
      <CardHeader>
        <div className="flex items-center gap-2.5">
          <div className="grid size-7 shrink-0 place-items-center rounded-sm bg-primary font-mono text-[13px] font-bold text-primary-foreground">
            EF
          </div>
          <div className="flex flex-col">
            <CardTitle className="text-sm">Eidos Factory Console</CardTitle>
            <span className="mono text-[11px] text-muted-foreground">{heading}</span>
          </div>
        </div>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        <p className="m-0 text-[13.5px] text-ink-secondary">{details}</p>
        {stack && (
          <pre className="m-0 overflow-x-auto rounded-sm border border-border bg-secondary p-3 font-mono text-xs break-words whitespace-pre-wrap">
            {stack}
          </pre>
        )}
      </CardContent>
      <CardFooter className="justify-start">
        <Button asChild variant="default" size="sm">
          {useAnchors ? (
            <a href="/">Return to Mission Control</a>
          ) : (
            <Link to="/">Return to Mission Control</Link>
          )}
        </Button>
        <Button asChild variant="outline" size="sm">
          {useAnchors ? <a href="/tickets">Tickets Queue</a> : <Link to="/tickets">Tickets Queue</Link>}
        </Button>
      </CardFooter>
    </Card>
  );
}
