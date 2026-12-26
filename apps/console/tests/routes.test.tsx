import { describe, expect, it } from "vitest";
import { createOperatorSessionCookie } from "../app/lib/session.server";
import { action as approvalsAction } from "../app/routes/approvals";
import { action as auditAction } from "../app/routes/audit";
import { shouldRevalidate } from "../app/routes/console-layout";
import { action as locksAction } from "../app/routes/locks";
import { action as missionControlAction } from "../app/routes/mission-control";
import { action as ticketDetailAction } from "../app/routes/ticket-detail";
import { action as ticketsAction, computeVirtualWindow } from "../app/routes/tickets";
import { action as wavesAction } from "../app/routes/waves";

async function withSessionCookie(fn: (cookie: string) => Promise<void>) {
  const prevToken = process.env.FACTORY_API_TOKEN;
  const prevSecret = process.env.CONSOLE_SESSION_SECRET;
  process.env.FACTORY_API_TOKEN = "test-api-token";
  process.env.CONSOLE_SESSION_SECRET = "test-session-secret-at-least-32-chars";
  try {
    const setCookie = await createOperatorSessionCookie("qa@ops");
    await fn(setCookie.split(";")[0] ?? "");
  } finally {
    if (prevToken === undefined) delete process.env.FACTORY_API_TOKEN;
    else process.env.FACTORY_API_TOKEN = prevToken;
    if (prevSecret === undefined) delete process.env.CONSOLE_SESSION_SECRET;
    else process.env.CONSOLE_SESSION_SECRET = prevSecret;
  }
}

describe("Route validation, virtualization, and revalidation behavior", () => {
  it("computes bounded virtualization windows for comfortable and compact row heights", () => {
    const comfortable = computeVirtualWindow(1000, 0, 50, 560, 8);
    expect(comfortable.startIndex).toBe(0);
    expect(comfortable.endIndex).toBe(28);
    expect(comfortable.totalHeight).toBe(50_000);

    const scrolledCompact = computeVirtualWindow(100, 4200, 42, 560, 4);
    expect(scrolledCompact.startIndex).toBe(82);
    expect(scrolledCompact.endIndex).toBe(100);
    expect(scrolledCompact.totalHeight).toBe(4200);

    // Clamps stale scrollTop after shrinking from 1,000 items to 10 items
    const clamped = computeVirtualWindow(10, 2000, 50, 560, 8);
    expect(clamped.startIndex).toBe(0);
    expect(clamped.endIndex).toBe(10);
    expect(clamped.totalHeight).toBe(500);
  });

  it("skips layout revalidation on same-route GET query updates but refreshes on mutations", () => {
    expect(
      shouldRevalidate({
        currentUrl: new URL("http://console.local/tickets"),
        nextUrl: new URL("http://console.local/tickets?state=building"),
        formMethod: undefined,
        defaultShouldRevalidate: true,
      } as never),
    ).toBe(false);

    expect(
      shouldRevalidate({
        currentUrl: new URL("http://console.local/tickets"),
        nextUrl: new URL("http://console.local/tickets?state=building"),
        formMethod: "POST",
        defaultShouldRevalidate: true,
      } as never),
    ).toBe(true);

    expect(
      shouldRevalidate({
        currentUrl: new URL("http://console.local/tickets"),
        nextUrl: new URL("http://console.local/approvals"),
        formMethod: undefined,
        defaultShouldRevalidate: true,
      } as never),
    ).toBe(true);
  });

  it("rejects invalid integer form values with HTTP 400 across mutating route actions", async () => {
    await withSessionCookie(async (cookie) => {
      const makePost = (url: string, fields: Record<string, string>) => {
        const fd = new FormData();
        for (const [k, v] of Object.entries(fields)) fd.set(k, v);
        return new Request(url, {
          method: "POST",
          headers: { Cookie: cookie },
          body: fd,
        });
      };

      const mcRes = await missionControlAction({
        request: makePost("http://console.local/", {
          intent: "trigger_archive",
          repo_id: "1",
          keep_recent: "abc",
        }),
        params: {},
        context: {},
      } as never);
      expect((mcRes as Response).status).toBe(400);

      const auditRes = await auditAction({
        request: makePost("http://console.local/audit", {
          repo_id: "1",
          keep_recent: "9999",
        }),
        params: {},
        context: {},
      } as never);
      expect((auditRes as Response).status).toBe(400);

      const ticketBadPrio = await ticketsAction({
        request: makePost("http://console.local/tickets", {
          intent: "create_ticket",
          title: "Test",
          priority: "urgent",
        }),
        params: {},
        context: {},
      } as never);
      expect((ticketBadPrio as Response).status).toBe(400);

      const ticketNoTitle = await ticketsAction({
        request: makePost("http://console.local/tickets", {
          intent: "create_ticket",
          title: "   ",
          priority: "50",
        }),
        params: {},
        context: {},
      } as never);
      expect((ticketNoTitle as Response).status).toBe(400);

      const approvalsBadId = await approvalsAction({
        request: makePost("http://console.local/approvals", {
          intent: "approve_spec",
          ticket_id: "abc",
        }),
        params: {},
        context: {},
      } as never);
      expect((approvalsBadId as Response).status).toBe(400);

      const locksBadId = await locksAction({
        request: makePost("http://console.local/locks", { ticket_id: "0" }),
        params: {},
        context: {},
      } as never);
      expect((locksBadId as Response).status).toBe(400);

      const detailBadId = await ticketDetailAction({
        request: makePost("http://console.local/tickets/nope", { intent: "cancel_ticket" }),
        params: { ticketId: "nope" },
        context: {},
      } as never);
      expect((detailBadId as Response).status).toBe(400);

      const waveBadIntent = await wavesAction({
        request: makePost("http://console.local/waves", { intent: "unknown" }),
        params: {},
        context: {},
      } as never);
      expect((waveBadIntent as Response).status).toBe(400);

      const waveBadRepo = await wavesAction({
        request: makePost("http://console.local/waves", {
          intent: "run_wave",
          repo_id: "invalid",
        }),
        params: {},
        context: {},
      } as never);
      expect((waveBadRepo as Response).status).toBe(400);
    });
  });
});
