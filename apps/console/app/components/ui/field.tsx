import type * as React from "react";

import { Label } from "~/components/ui/label";
import { cn } from "~/lib/utils";

export function FieldGroup({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="field-group"
      className={cn("flex flex-col gap-3.5", className)}
      {...props}
    />
  );
}

export function Field({
  className,
  orientation = "vertical",
  ...props
}: React.ComponentProps<"div"> & { orientation?: "vertical" | "horizontal" }) {
  return (
    <div
      data-slot="field"
      data-orientation={orientation}
      className={cn(
        "flex min-w-0 gap-1.5",
        orientation === "horizontal" ? "flex-row items-center gap-2" : "flex-col",
        className,
      )}
      {...props}
    />
  );
}

export function FieldLabel({ className, ...props }: React.ComponentProps<typeof Label>) {
  return <Label data-slot="field-label" className={className} {...props} />;
}

export function FieldDescription({ className, ...props }: React.ComponentProps<"p">) {
  return (
    <p
      data-slot="field-description"
      className={cn("m-0 text-xs text-muted-foreground", className)}
      {...props}
    />
  );
}

export function FieldSet({ className, ...props }: React.ComponentProps<"fieldset">) {
  return (
    <fieldset
      data-slot="field-set"
      className={cn("m-0 flex flex-col gap-2 border-0 p-0", className)}
      {...props}
    />
  );
}

export function FieldLegend({ className, ...props }: React.ComponentProps<"legend">) {
  return (
    <legend
      data-slot="field-legend"
      className={cn("p-0 text-xs font-semibold text-ink-secondary", className)}
      {...props}
    />
  );
}
