import { cva, type VariantProps } from "class-variance-authority";
import type * as React from "react";

import { cn } from "~/lib/utils";

const alertVariants = cva(
  "flex items-center justify-between gap-3 rounded-md border px-3.5 py-2.5 text-[13px] [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4",
  {
    variants: {
      variant: {
        default: "border-border bg-secondary text-foreground",
        info: "border-info/50 bg-info-bg text-info",
        warning: "border-warning/60 bg-warning-bg text-warning",
        success: "border-success/60 bg-success-bg text-success",
        danger: "border-destructive/60 bg-destructive-bg text-destructive",
      },
    },
    defaultVariants: {
      variant: "default",
    },
  },
);

export function Alert({
  className,
  variant,
  role = "status",
  ...props
}: React.ComponentProps<"div"> & VariantProps<typeof alertVariants>) {
  return (
    <div
      data-slot="alert"
      role={role}
      className={cn(alertVariants({ variant }), className)}
      {...props}
    />
  );
}

export function AlertTitle({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="alert-title"
      className={cn("font-semibold leading-snug", className)}
      {...props}
    />
  );
}

export function AlertDescription({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="alert-description"
      className={cn("flex min-w-0 flex-1 flex-wrap items-center gap-1.5 text-[13px]", className)}
      {...props}
    />
  );
}
