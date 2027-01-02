# Multi-stage production SSR image for the Eidos Factory Web Console (CNT-WEB-CONSOLE).
# Runs as non-root UID 1000:1000 with read-only root filesystem compatibility and root-owned /app.
# Stateless presentation tier: no direct database access, Forge credentials, or LLM/ML SDKs.
FROM node:26-slim AS builder

ENV PNPM_HOME="/pnpm"
ENV PATH="$PNPM_HOME:$PATH"
RUN corepack enable && corepack prepare pnpm@12.21.0 --activate

WORKDIR /app
COPY apps/web-console/package.json apps/web-console/pnpm-lock.yaml apps/web-console/pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile

COPY apps/web-console/app ./app
COPY apps/web-console/public ./public
COPY apps/web-console/server.mjs ./server.mjs
COPY apps/web-console/react-router.config.ts apps/web-console/tsconfig.json apps/web-console/vite.config.ts ./
RUN pnpm run build \
    && pnpm prune --prod

FROM node:26-slim AS runtime

RUN groupadd --gid 1000 console 2>/dev/null || true \
    && id -u 1000 >/dev/null 2>&1 || useradd --uid 1000 --gid 1000 --create-home --shell /bin/bash console

WORKDIR /app
COPY --from=builder --chown=root:root /app/node_modules ./node_modules
COPY --from=builder --chown=root:root /app/build ./build
COPY --from=builder --chown=root:root /app/public ./public
COPY --from=builder --chown=root:root /app/server.mjs ./server.mjs
COPY --from=builder --chown=root:root /app/package.json ./package.json
RUN chmod -R a+rX,go-w /app

USER 1000:1000
ENV NODE_ENV=production
ENV PORT=3000

EXPOSE 3000
CMD ["node", "./server.mjs", "./build/server/index.js"]
