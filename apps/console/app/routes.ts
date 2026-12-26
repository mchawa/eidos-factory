import { type RouteConfig, index, layout, route } from "@react-router/dev/routes";

export default [
  route("healthz", "routes/healthz.ts"),
  route("login", "routes/login.tsx"),
  route("logout", "routes/logout.tsx"),
  route("setup", "routes/setup.tsx"),
  route("api/events", "routes/api.events.ts"),
  route("api/blast-radius", "routes/api.blast-radius.ts"),
  route("api/allocations/preview", "routes/api.allocations.preview.ts"),
  route("api/revisions", "routes/api.revisions.ts"),
  layout("routes/console-layout.tsx", [
    index("routes/mission-control.tsx"),
    route("index", "routes/remote-index.tsx"),
    route("approvals", "routes/approvals.tsx"),
    route("tickets", "routes/tickets.tsx"),
    route("tickets/:ticketId", "routes/ticket-detail.tsx"),
    route("locks", "routes/locks.tsx"),
    route("waves", "routes/waves.tsx"),
    route("agents", "routes/agents.tsx"),
    route("audit", "routes/audit.tsx"),
  ]),
] satisfies RouteConfig;
