import type { TicketState } from "./types";

export const TICKET_PIPELINE_STAGES: readonly TicketState[] = [
  "queued",
  "triaging",
  "planning",
  "awaiting_spec_approval",
  "waiting_lock",
  "building",
  "verifying",
  "reviewing",
  "awaiting_merge",
  "merging",
  "merged",
];

export const TERMINAL_ERROR_STATES: readonly TicketState[] = ["blocked", "failed", "cancelled"];

export type StatusTone = "neutral" | "info" | "warning" | "success" | "danger";

export function stateTone(state: string): StatusTone {
  switch (state) {
    case "merged":
    case "closed":
    case "promote":
      return "success";
    case "awaiting_spec_approval":
    case "waiting_lock":
    case "awaiting_merge":
    case "bisecting":
    case "half_open":
    case "hold":
      return "warning";
    case "failed":
    case "blocked":
    case "aborted":
    case "open":
    case "rollback":
      return "danger";
    case "triaging":
    case "planning":
    case "building":
    case "verifying":
    case "reviewing":
    case "merging":
    case "assembling":
    case "testing":
      return "info";
    default:
      return "neutral";
  }
}

export function humanizeState(state: string): string {
  return state.replaceAll("_", " ");
}

export function shortHash(hash: string | null | undefined, chars = 12): string {
  if (!hash) return "—";
  return hash.length <= chars ? hash : hash.slice(0, chars);
}

export function formatPercent(value: number | null | undefined, digits = 1): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return `${(value * 100).toFixed(digits)}%`;
}

export function formatNumber(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return new Intl.NumberFormat("en-US", { maximumFractionDigits: 1 }).format(value);
}

export function formatCompactTokens(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(2)}M`;
  if (value >= 1_000) return `${(value / 1_000).toFixed(1)}k`;
  return String(Math.round(value));
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || Number.isNaN(seconds)) return "—";
  if (seconds < 60) return `${Math.round(seconds)}s`;
  const mins = Math.floor(seconds / 60);
  const rem = Math.round(seconds % 60);
  if (mins < 60) return rem > 0 ? `${mins}m ${rem}s` : `${mins}m`;
  const hrs = Math.floor(mins / 60);
  const remMins = mins % 60;
  return `${hrs}h ${remMins}m`;
}

export function formatRelativeAge(isoDate: string | null | undefined, nowMs = Date.now()): string {
  if (!isoDate) return "—";
  const ts = Date.parse(isoDate);
  if (Number.isNaN(ts)) return "—";
  const diffSec = Math.max(0, Math.floor((nowMs - ts) / 1000));
  if (diffSec < 60) return `${diffSec}s ago`;
  const mins = Math.floor(diffSec / 60);
  if (mins < 60) return `${mins}m ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `${hrs}h ${mins % 60}m ago`;
  const days = Math.floor(hrs / 24);
  return `${days}d ${hrs % 24}h ago`;
}
