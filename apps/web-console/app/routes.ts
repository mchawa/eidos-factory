import { type RouteConfig, index, layout, route } from "@react-router/dev/routes";

export default [
  route("healthz", "routes/healthz.ts"),
  route("login", "routes/login.tsx"),
  route("logout", "routes/logout.tsx"),
  route("repos/:repoId/portal", "routes/repo-portal-open.ts"),
  route("repos/:repoId/snapshots", "routes/repo-snapshots.ts"),
  route("portal/:ticket", "routes/portal-proxy.ts", { id: "portal-proxy-root" }),
  route("portal/:ticket/*", "routes/portal-proxy.ts", { id: "portal-proxy-asset" }),
  layout("routes/console-layout.tsx", [
    index("routes/repos.tsx"),
    route("jobs", "routes/jobs.tsx"),
    route("tokens", "routes/tokens.tsx"),
    route("settings", "routes/settings.tsx"),
  ]),
] satisfies RouteConfig;
