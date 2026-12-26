export interface ParseIntOptions {
  min?: number;
  max?: number;
  defaultValue?: number;
}

/**
 * Strictly parse an integer from form/query/JSON input.
 * - Returns `defaultValue` only when the input is missing (`null`/`undefined`) or blank string.
 * - Returns `null` when non-blank input is not a finite integer or violates `[min, max]`.
 */
export function parseIntStrict(
  raw: unknown,
  { min, max, defaultValue }: ParseIntOptions = {},
): number | null {
  if (raw === null || raw === undefined) {
    return defaultValue ?? null;
  }
  let parsed: number;
  if (typeof raw === "number") {
    parsed = raw;
  } else {
    const trimmed = String(raw).trim();
    if (!trimmed) {
      return defaultValue ?? null;
    }
    if (!/^-?\d+$/.test(trimmed)) {
      return null;
    }
    parsed = Number(trimmed);
  }
  if (!Number.isInteger(parsed)) {
    return null;
  }
  if (min !== undefined && parsed < min) {
    return null;
  }
  if (max !== undefined && parsed > max) {
    return null;
  }
  return parsed;
}
