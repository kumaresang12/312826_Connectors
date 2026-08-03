# syntax=docker/dockerfile:1.7
# ---------------------------------------------------------------------------
# Shared Dockerfile for every runnable service in this workspace.
#
# One recipe, many services. Which service the image runs is picked at
# BUILD time via the ``SERVICE`` build-arg (canonical name, matching
# the ``services/<name>`` directory) and executed at RUN time via
# ``python -m <module>``.
#
# Example:
#
#     docker build \
#         --build-arg SERVICE=control-plane-api \
#         --build-arg MODULE=control_plane_api \
#         -f deploy/local/services.Dockerfile \
#         -t cf/control-plane-api:dev \
#         .
#
# For docker-compose the build-args are set per-service; see
# deploy/local/docker-compose.yaml.
#
# The image is intentionally NOT multi-stage today: the workspace is
# uv-managed and every service depends on multiple sibling packages,
# so a single ``uv sync`` step keeps the recipe simple. A slimmer
# multi-stage variant can land later; correctness first.
# ---------------------------------------------------------------------------

FROM python:3.12-slim AS base

# Non-root by default. UID/GID 10001 chosen to stay well clear of
# anything the base image reserves.
ARG APP_UID=10001
ARG APP_GID=10001

# Baseline OS deps:
#   * `curl` for /healthz probes and manual poking in dev
#   * `ca-certificates` so httpx / hvac trust real TLS roots
#   * `tini` as a proper PID 1 so SIGTERM propagates to the Python
#     process (uvicorn + our worker rely on it for clean shutdown).
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        curl \
        ca-certificates \
        tini \
    && rm -rf /var/lib/apt/lists/*

# Install uv. Pinned to a specific version so the image is
# reproducible; bump this deliberately.
ARG UV_VERSION=0.4.20
ADD https://astral.sh/uv/${UV_VERSION}/install.sh /tmp/uv-install.sh
# Force the installer to drop uv/uvx in a known dir. Different uv releases
# have defaulted to either ~/.local/bin or ~/.cargo/bin depending on the
# host arch, which broke reproducibility; pin it via UV_INSTALL_DIR.
#
# NOTE: the installer treats UV_INSTALL_DIR as a *prefix* and appends
# ``/bin`` itself (so ``UV_INSTALL_DIR=/usr/local`` -> ``/usr/local/bin/uv``).
# Setting it to ``/usr/local/bin`` would land the binary at
# ``/usr/local/bin/bin/uv`` which is NOT on PATH.
RUN UV_INSTALL_DIR=/usr/local UV_UNMANAGED_INSTALL=1 sh /tmp/uv-install.sh \
    && rm /tmp/uv-install.sh \
    && uv --version

# Create the app user + workspace dir.
RUN groupadd --system --gid ${APP_GID} app \
    && useradd --system --uid ${APP_UID} --gid ${APP_GID} --create-home --shell /bin/bash app \
    && mkdir -p /workspace \
    && chown -R app:app /workspace

WORKDIR /workspace

# Copy the whole workspace. This gives every service access to every
# sibling library it imports; ``uv sync`` below installs them editable
# via the [tool.uv.workspace] declaration in the root pyproject.toml.
#
# NOTE: use a .dockerignore at the repo root to keep this cheap (see
# deploy/local/.dockerignore).
COPY --chown=app:app . /workspace

# Install workspace + dev extra. The dev extra pulls in every service
# and library editable, plus test tooling. The image stays "fat" on
# purpose for local dev; production images will pick a leaner extra
# set per service.
USER app
ENV PATH="/workspace/.venv/bin:/home/app/.local/bin:${PATH}" \
    UV_LINK_MODE=copy \
    VIRTUAL_ENV=/workspace/.venv \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    # Default 30s is too tight for large wheels (botocore is ~14MiB) on a
    # slow link; give the resolver more headroom so a single slow fetch
    # doesn't fail the whole image build.
    UV_HTTP_TIMEOUT=180

# Install the whole workspace (every service + library, editable).
# The service pyprojects now list ``uvicorn``, ``fastapi``,
# ``aiokafka`` etc. as MAIN dependencies (not optional extras), so a
# plain ``uv sync --extra dev`` installs every runtime dep every
# service imports at startup. Historically these lived under a
# per-service ``[server]`` / ``[kafka]`` extra, but uv 0.4.x does
# not traverse workspace-member extras from a root ``uv sync``
# (``--all-extras`` only expands the root project's extras), which
# left the containers booting with ``ModuleNotFoundError: 'uvicorn'``.
# See docs/planning/issues.md for the failure trace that motivated the flip.
#
# Whenever a service pyproject changes, run ``uv lock`` on the host
# and commit the updated ``uv.lock`` before rebuilding so the image
# stays reproducible.
RUN uv sync --frozen --extra dev \
    && test -x /workspace/.venv/bin/python \
    && /workspace/.venv/bin/python -c "import uvicorn, fastapi, pydantic_settings, aiokafka"

# ---------------------------------------------------------------------------
# Per-service runtime configuration.
# ---------------------------------------------------------------------------

# Canonical name of the service (matches services/<name>). Used only
# for the OCI label + healthcheck; the actual entry point is picked by
# MODULE below.
ARG SERVICE=control-plane-api
# Python module executed via ``python -m ${MODULE}``. Must be the
# service's importable package (underscored), e.g. `control_plane_api`.
ARG MODULE=control_plane_api
# Port the service binds. Overridden per-service in compose.
ARG PORT=8080

LABEL org.opencontainers.image.title="cf-${SERVICE}" \
      org.opencontainers.image.source="https://github.com/redacted/connector-framework" \
      org.opencontainers.image.licenses="Apache-2.0"

ENV CF_SERVICE_MODULE="${MODULE}" \
    CF_SERVICE_PORT="${PORT}"

EXPOSE ${PORT}

# Healthcheck: run the service's `--check` flag inside the container.
# Every runnable service in this repo implements ``--check`` (see the
# per-service ``__main__.py``): it builds the composition and exits 0
# without binding a port. That's a stronger probe than a plain HTTP
# healthcheck because it exercises settings + optional-import wiring.
# The healthcheck and CMD invoke the venv's interpreter by ABSOLUTE
# path. Relying on ``$PATH`` bit us historically: some base images
# ship a ``/usr/local/bin/python`` that wins over an ENV-set PATH
# under ``sh -c``, silently running the service against system Python
# where nothing is installed (ModuleNotFoundError: uvicorn). The
# absolute path removes that class of failure entirely.
HEALTHCHECK --interval=15s --timeout=10s --start-period=20s --retries=5 \
    CMD /workspace/.venv/bin/python -m ${CF_SERVICE_MODULE} --check || exit 1

# tini as PID 1 so SIGTERM reaches the Python process cleanly.
ENTRYPOINT ["/usr/bin/tini", "--"]
# Default command runs the service. The port arg is passed both via
# env (for the settings prefix used by that specific service) and via
# --port (uvicorn) so services with different env prefixes are all
# served without a per-service CMD.
CMD ["sh", "-c", "exec /workspace/.venv/bin/python -m ${CF_SERVICE_MODULE} --port ${CF_SERVICE_PORT}"]