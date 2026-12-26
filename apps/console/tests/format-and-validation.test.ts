import { describe, expect, it } from "vitest";
import {
  formatCompactTokens,
  formatDuration,
  formatNumber,
  formatPercent,
  formatRelativeAge,
  humanizeState,
  shortHash,
  stateTone,
} from "../app/lib/format";
import { parseIntStrict } from "../app/lib/validation";

describe("format helpers", () => {
  it("maps workflow states to semantic tones and humanizes underscores", () => {
    expect(stateTone("merged")).toBe("success");
    expect(stateTone("awaiting_spec_approval")).toBe("warning");
    expect(stateTone("failed")).toBe("danger");
    expect(stateTone("building")).toBe("info");
    expect(stateTone("queued")).toBe("neutral");
    expect(humanizeState("awaiting_spec_approval")).toBe("awaiting spec approval");
  });

  it("handles null, undefined, NaN, and edge ranges across formatters", () => {
    expect(shortHash(null)).toBe("—");
    expect(shortHash("abcdef")).toBe("abcdef");
    expect(shortHash("a".repeat(20), 8)).toBe("aaaaaaaa");

    expect(formatPercent(null)).toBe("—");
    expect(formatPercent(Number.NaN)).toBe("—");
    expect(formatPercent(0.875, 1)).toBe("87.5%");

    expect(formatNumber(undefined)).toBe("—");
    expect(formatNumber(12345.67)).toBe("12,345.7");

    expect(formatCompactTokens(null)).toBe("—");
    expect(formatCompactTokens(42)).toBe("42");
    expect(formatCompactTokens(1500)).toBe("1.5k");
    expect(formatCompactTokens(2_500_000)).toBe("2.50M");

    expect(formatDuration(undefined)).toBe("—");
    expect(formatDuration(45)).toBe("45s");
    expect(formatDuration(120)).toBe("2m");
    expect(formatDuration(135)).toBe("2m 15s");
    expect(formatDuration(3720)).toBe("1h 2m");

    const now = Date.parse("2026-12-26T12:00:00Z");
    expect(formatRelativeAge(null, now)).toBe("—");
    expect(formatRelativeAge("not-a-date", now)).toBe("—");
    expect(formatRelativeAge("2026-12-26T12:05:00Z", now)).toBe("0s ago");
    expect(formatRelativeAge("2026-12-26T11:59:30Z", now)).toBe("30s ago");
    expect(formatRelativeAge("2026-12-26T11:40:00Z", now)).toBe("20m ago");
    expect(formatRelativeAge("2026-12-26T09:30:00Z", now)).toBe("2h 30m ago");
    expect(formatRelativeAge("2026-12-24T09:00:00Z", now)).toBe("2d 3h ago");
  });
});

describe("parseIntStrict validation helper", () => {
  it("distinguishes missing/blank input from invalid or out-of-range values", () => {
    expect(parseIntStrict(null, { defaultValue: 5 })).toBe(5);
    expect(parseIntStrict(undefined, { defaultValue: 5 })).toBe(5);
    expect(parseIntStrict("   ", { defaultValue: 5 })).toBe(5);
    expect(parseIntStrict("   ")).toBeNull();

    expect(parseIntStrict("42", { min: 1, max: 100 })).toBe(42);
    expect(parseIntStrict(3, { min: 1, max: 5 })).toBe(3);

    expect(parseIntStrict("abc", { defaultValue: 5 })).toBeNull();
    expect(parseIntStrict("3.14", { defaultValue: 5 })).toBeNull();
    expect(parseIntStrict(Number.NaN, { defaultValue: 5 })).toBeNull();
    expect(parseIntStrict(Number.POSITIVE_INFINITY, { defaultValue: 5 })).toBeNull();
    expect(parseIntStrict(0, { min: 1, max: 5 })).toBeNull();
    expect(parseIntStrict(6, { min: 1, max: 5 })).toBeNull();
  });
});
