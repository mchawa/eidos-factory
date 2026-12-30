import { AlertTriangle, Check, Copy } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { Button } from "~/components/ui/button";

function legacyCopyText(text: string): boolean {
  if (typeof document === "undefined") return false;
  const previousFocus = document.activeElement as HTMLElement | null;
  const field = document.createElement("textarea");
  field.value = text;
  field.setAttribute("readonly", "");
  field.style.cssText = "position:fixed;inset-block-start:0;opacity:0";
  document.body.append(field);
  field.select();
  try {
    return typeof document.execCommand === "function" && document.execCommand("copy");
  } catch {
    return false;
  } finally {
    field.remove();
    previousFocus?.focus?.({ preventScroll: true });
  }
}

export function CopySnippetButton({
  text,
  ariaLabel,
  label = "Copy",
  id,
}: {
  text: string;
  ariaLabel: string;
  label?: string;
  id?: string;
}) {
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
  const [statusMessage, setStatusMessage] = useState("");
  const lastAnnouncementRef = useRef("");
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) clearTimeout(timerRef.current);
    };
  }, []);

  const handleCopy = async () => {
    if (timerRef.current !== null) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }

    let ok = false;
    try {
      if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
        ok = true;
      } else {
        ok = legacyCopyText(text);
      }
    } catch {
      ok = legacyCopyText(text);
    }

    let msg = ok ? "Copied" : "Copy failed";
    if (msg === lastAnnouncementRef.current) {
      msg += "\u00A0";
    }
    lastAnnouncementRef.current = msg;
    setState(ok ? "copied" : "failed");
    setStatusMessage(msg);

    timerRef.current = setTimeout(() => {
      setState("idle");
      setStatusMessage("");
      timerRef.current = null;
    }, 2000);
  };

  return (
    <span className="inline-flex items-center gap-1.5">
      <Button
        id={id}
        type="button"
        variant="outline"
        size="sm"
        aria-label={ariaLabel}
        data-copied={state === "copied" ? "" : undefined}
        data-failed={state === "failed" ? "" : undefined}
        onClick={handleCopy}
      >
        {state === "copied" ? (
          <Check data-icon="inline-start" className="text-success" aria-hidden="true" />
        ) : state === "failed" ? (
          <AlertTriangle data-icon="inline-start" className="text-destructive" aria-hidden="true" />
        ) : (
          <Copy data-icon="inline-start" aria-hidden="true" />
        )}
        <span>{label}</span>
      </Button>
      <span
        role="status"
        className={
          state === "idle"
            ? "pointer-events-none text-[11px] font-medium opacity-0 transition-opacity"
            : state === "copied"
              ? "text-[11px] font-medium text-success opacity-100 transition-opacity"
              : "text-[11px] font-medium text-destructive opacity-100 transition-opacity"
        }
      >
        {statusMessage}
      </span>
    </span>
  );
}
