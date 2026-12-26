import { Badge, type badgeVariants } from "~/components/ui/badge";
import { humanizeState, stateTone, type StatusTone } from "~/lib/format";
import { cn } from "~/lib/utils";
import type { VariantProps } from "class-variance-authority";

const TONE_DOT_CLASS: Record<StatusTone, string> = {
  neutral: "bg-muted-foreground",
  info: "bg-info",
  warning: "bg-warning",
  success: "bg-success",
  danger: "bg-destructive",
};

export function StatusBadge({
  value,
  tone,
  label,
  className,
}: {
  value: string;
  tone?: StatusTone;
  label?: string;
  className?: string;
}) {
  const resolvedTone = tone ?? stateTone(value);
  const variant = resolvedTone as VariantProps<typeof badgeVariants>["variant"];
  return (
    <Badge variant={variant} className={cn("lowercase", className)}>
      <span
        className={cn("size-[7px] shrink-0 rounded-full", TONE_DOT_CLASS[resolvedTone])}
        aria-hidden="true"
      />
      {label ?? humanizeState(value)}
    </Badge>
  );
}
