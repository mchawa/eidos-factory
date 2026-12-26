import { cva, type VariantProps } from "class-variance-authority";
import { Slot as SlotPrimitive } from "radix-ui";
import type * as React from "react";

import { cn } from "~/lib/utils";

const buttonVariants = cva(
  "inline-flex shrink-0 cursor-pointer items-center justify-center gap-1.5 whitespace-nowrap rounded-sm border text-[13px] font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring disabled:cursor-not-allowed disabled:opacity-55 [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4",
  {
    variants: {
      variant: {
        default:
          "border-primary bg-primary text-primary-foreground hover:border-primary-hover hover:bg-primary-hover",
        outline:
          "border-input bg-card text-foreground hover:bg-accent",
        secondary:
          "border-border bg-secondary text-secondary-foreground hover:bg-accent",
        success:
          "border-success bg-success text-success-foreground hover:brightness-95",
        destructive:
          "border-destructive bg-destructive-bg text-destructive hover:bg-destructive hover:text-destructive-foreground",
        ghost:
          "border-transparent bg-transparent text-ink-secondary hover:bg-secondary hover:text-foreground",
        link: "border-transparent bg-transparent px-0 text-primary underline-offset-4 hover:underline",
      },
      size: {
        default: "min-h-9 px-3 py-1.5",
        sm: "min-h-7 px-2.5 py-1 text-xs [&_svg:not([class*='size-'])]:size-3.5",
        lg: "min-h-10 px-4 py-2 text-sm",
        icon: "size-9",
        "icon-sm": "size-7 min-h-7 min-w-7 [&_svg:not([class*='size-'])]:size-3.5",
      },
    },
    defaultVariants: {
      variant: "outline",
      size: "default",
    },
  },
);

export function Button({
  className,
  variant,
  size,
  asChild = false,
  ...props
}: React.ComponentProps<"button"> &
  VariantProps<typeof buttonVariants> & {
    asChild?: boolean;
  }) {
  const Comp = asChild ? SlotPrimitive.Root : "button";
  return (
    <Comp
      data-slot="button"
      className={cn(buttonVariants({ variant, size }), className)}
      {...props}
    />
  );
}

export { buttonVariants };
