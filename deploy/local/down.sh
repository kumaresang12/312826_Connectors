#!/usr/bin/env bash
#
# Stop the unified local stack (base + keycloak override) in one shot.
#
#   ./deploy/local/down.sh          # stop + remove containers, keep volumes
#   ./deploy/local/down.sh -v       # also drop volumes (wipes all data)
#
# Any extra args are forwarded to `docker compose down`.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
base="$here/docker-compose.yaml"
kc="$here/keycloak/docker-compose.keycloak.yaml"

compose_files=(-f "$base" -f "$kc")
# Same override up.sh layered, so `-v` also drops the memory backend's
# volumes instead of orphaning them.
# shellcheck source=memory/select.sh
source "$here/memory/select.sh"

# Every profile up.sh can enable, so profile-gated services (Temporal + the
# ingestion worker, and the webhook receiver) are torn down too rather than
# left running. Naming a profile whose services were never started is a no-op,
# so this needs no CF_WEBHOOK_SINK check.
docker compose "${compose_files[@]}" \
  --profile temporal --profile webhook-sink \
  down --remove-orphans "$@"
