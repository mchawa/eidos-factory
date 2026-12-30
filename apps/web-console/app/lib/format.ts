export type StatusTone = "neutral" | "info" | "warning" | "success" | "danger";

export function stateTone(state: string): StatusTone {
  switch (state.toLowerCase()) {
    case "succeeded":
    case "healthy":
    case "ready":
    case "active":
    case "enabled":
    case "ok":
      return "success";
    case "running":
    case "read":
      return "info";
    case "queued":
    case "warming":
    case "degraded":
    case "expired":
    case "admin":
      return "warning";
    case "failed":
    case "unhealthy":
    case "unreachable":
    case "revoked":
    case "error":
      return "danger";
    case "cancelled":
    case "disabled":
    case "paused":
    default:
      return "neutral";
  }
}

export function humanizeState(state: string): string {
  return state.replaceAll("_", " ");
}

export function shortHash(hash: string | null | undefined, chars = 8): string {
  if (!hash) return "—";
  return hash.length <= chars ? hash : hash.slice(0, chars);
}

export function formatNumber(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return new Intl.NumberFormat("en-US", { maximumFractionDigits: 1 }).format(value);
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || Number.isNaN(bytes) || bytes < 0) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GiB`;
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || Number.isNaN(seconds) || seconds < 0) return "—";
  if (seconds < 1) return `${Math.round(seconds * 1000)}ms`;
  if (seconds < 60) return `${Math.round(seconds)}s`;
  const mins = Math.floor(seconds / 60);
  const rem = Math.round(seconds % 60);
  if (mins < 60) return rem > 0 ? `${mins}m ${rem}s` : `${mins}m`;
  const hrs = Math.floor(mins / 60);
  const remMins = mins % 60;
  return `${hrs}h ${remMins}m`;
}

export function formatDurationMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || Number.isNaN(ms) || ms < 0) return "—";
  if (ms < 1000) return `${Math.round(ms)}ms`;
  return formatDuration(ms / 1000);
}

export function formatJobDuration(
  startedAt: string | null | undefined,
  finishedAt: string | null | undefined,
  nowMs = Date.now(),
): string {
  if (!startedAt) return "—";
  const startMs = Date.parse(startedAt);
  if (Number.isNaN(startMs)) return "—";
  const endMs = finishedAt ? Date.parse(finishedAt) : nowMs;
  if (Number.isNaN(endMs)) return "—";
  return formatDurationMs(Math.max(0, endMs - startMs));
}

export function formatRelativeAge(isoDate: string | null | undefined, nowMs = Date.now()): string {
  if (!isoDate) return "—";
  const ts = Date.parse(isoDate);
  if (Number.isNaN(ts)) return "—";
  const diffSec = Math.floor((nowMs - ts) / 1000);
  if (diffSec < 0) {
    const ahead = Math.abs(diffSec);
    if (ahead < 60) return `in ${ahead}s`;
    const mins = Math.floor(ahead / 60);
    if (mins < 60) return `in ${mins}m`;
    const hrs = Math.floor(mins / 60);
    if (hrs < 24) return `in ${hrs}h`;
    const days = Math.floor(hrs / 24);
    return `in ${days}d`;
  }
  if (diffSec < 60) return `${diffSec}s ago`;
  const mins = Math.floor(diffSec / 60);
  if (mins < 60) return `${mins}m ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `${hrs}h ${mins % 60}m ago`;
  const days = Math.floor(hrs / 24);
  return `${days}d ${hrs % 24}h ago`;
}
