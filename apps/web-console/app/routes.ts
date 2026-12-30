import { type RouteConfig, index, layout, route } from "@react-router/dev/routes";

export default [
  route("healthz", "routes/healthz.ts"),
  route("login", "routes/login.tsx"),
  route("logout", "routes/logout.tsx"),
  layout("routes/console-layout.tsx", [
    index("routes/repos.tsx"),
    route("jobs", "routes/jobs.tsx"),
    route("tokens", "routes/tokens.tsx"),
    route("settings", "routes/settings.tsx"),
  ]),
] satisfies RouteConfig;
