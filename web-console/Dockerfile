# syntax=docker/dockerfile:1.7
# ---------------------------------------------------------------------------
# Dockerfile for the TanStack Start web console.
#
# Two stages:
#
#   1. `build` — install pnpm/npm deps and run `vite build` with the
#      Nitro `node-server` preset so the output is a plain Node bundle
#      (the repo default is `cloudflare`, which produces a Wrangler
#      shape we can't run in a container).
#
#   2. `runtime` — a small `node:20-slim` image that copies just
#      `.output/` and boots it via `node .output/server/index.mjs`.
#
# Build args:
#   * `VITE_API_BASE_URL` — Vite bakes this into the client bundle at
#     build time (there is no runtime env substitution for a static
#     Vite build). Pass it via compose so a laptop user hitting
#     `http://localhost:8091` still reaches the API at
#     `http://localhost:8080`.
#
# Example:
#
#     docker build \
#         --build-arg VITE_API_BASE_URL=http://localhost:8080 \
#         -f web-console/Dockerfile \
#         -t cf/web-console:dev \
#         web-console
# ---------------------------------------------------------------------------

# =============================================================================
# Stage 1 — build
# =============================================================================
FROM node:20-bookworm-slim AS build

WORKDIR /app

# Corepack ships with node:20; use it to pin pnpm without a global install.
# The repo checked in `bun.lock` alongside `package.json`; we ignore it and
# use npm (widely available, deterministic with the lockfile-free path via
# npm install) so the image doesn't need bun on PATH.
#
# If a future contributor commits `package-lock.json` we'll switch to
# `npm ci`; today `npm install` is the simplest correct path.

# Copy manifests first for better layer caching.
COPY package.json ./
# Copy any lockfiles that exist so npm can honour them when present.
# `bun.lock` is ignored by npm but harmless.
COPY bun.lock* ./

RUN npm install --no-audit --no-fund

# Now the rest of the source.
COPY . .

# Nitro build target. `node-server` produces `.output/server/index.mjs`
# runnable via `node`. Overriding here (not in vite.config.ts) keeps the
# repo's default Cloudflare target intact for the Lovable workflow.
ENV NITRO_PRESET=node-server

# Build-time API base URL — baked into the client bundle. Empty string
# means "same origin", which is the right default if the console is
# fronted by a reverse proxy that also serves /v1/*.
ARG VITE_API_BASE_URL=""
ENV VITE_API_BASE_URL=${VITE_API_BASE_URL}

# Build-time OIDC config — baked into the client bundle so the login
# initiator + tenant-lock activate (see src/lib/auth/session.ts). All
# empty (the default) keeps the permissive dev behaviour:
# isOidcConfigured() === false, no login guard, dev-tenant fallback.
ARG VITE_OIDC_AUTHORITY=""
ENV VITE_OIDC_AUTHORITY=${VITE_OIDC_AUTHORITY}
ARG VITE_OIDC_CLIENT_ID=""
ENV VITE_OIDC_CLIENT_ID=${VITE_OIDC_CLIENT_ID}
ARG VITE_OIDC_REDIRECT_URI=""
ENV VITE_OIDC_REDIRECT_URI=${VITE_OIDC_REDIRECT_URI}
ARG VITE_OIDC_TENANT_CLAIM=""
ENV VITE_OIDC_TENANT_CLAIM=${VITE_OIDC_TENANT_CLAIM}

RUN npm run build

# =============================================================================
# Stage 2 — runtime
# =============================================================================
FROM node:20-bookworm-slim AS runtime

# tini for clean SIGTERM propagation, curl for the healthcheck.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tini curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Non-root user, matching the UID/GID convention of the Python images.
ARG APP_UID=10001
ARG APP_GID=10001
RUN groupadd --system --gid ${APP_GID} app \
    && useradd --system --uid ${APP_UID} --gid ${APP_GID} --create-home --shell /bin/bash app

WORKDIR /app

# Copy the Nitro node-server bundle. This directory is self-contained:
# it includes its own node_modules under `.output/server/node_modules`
# (Nitro's server bundle is nft-traced).
COPY --from=build --chown=app:app /app/.output /app/.output

USER app

# Nitro's node-server preset honours PORT + HOST env vars.
ENV HOST=0.0.0.0 \
    PORT=8091 \
    NODE_ENV=production

EXPOSE 8091

# Simple HTTP healthcheck against the root document. TanStack Start
# always serves `/` even before the app hydrates.
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=5 \
    CMD curl -fsS http://127.0.0.1:${PORT}/ >/dev/null || exit 1

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["node", ".output/server/index.mjs"]
