import { humanizeState, stateTone, type StatusTone } from "~/lib/format";

export function StatusBadge({
  value,
  tone,
  label,
}: {
  value: string;
  tone?: StatusTone;
  label?: string;
}) {
  const resolvedTone = tone ?? stateTone(value);
  return (
    <span className={`badge badge-${resolvedTone}`}>
      <span className={`status-dot ${resolvedTone === "neutral" ? "" : resolvedTone}`} aria-hidden="true" />
      {label ?? humanizeState(value)}
    </span>
  );
}
