#!/usr/bin/env bash
#
# Single-command local deployment.
#
# Brings the *entire* connector-framework harness up as one unit — every
# service (Postgres, Kafka, Temporal + ingestion-worker, all northbound
# planes, control-plane API, web console) plus Keycloak, with real OIDC/JWT
# auth wired in. It is just a thin wrapper around the base compose file
# layered with the keycloak-mode override (so you never have to remember the
# two `-f` flags) and the `temporal` profile enabled (so the durable
# ingestion backbone + its worker come up with everything else, rather than
# staying gated behind a bare `docker compose up`).
#
#   ./deploy/local/up.sh            # build + (re)start the whole stack
#   ./deploy/local/up.sh --fresh    # also wipe the Keycloak realm volume so
#                                    # keycloak/realm-cf.json re-imports clean
#                                    # (needed after editing the realm)
#
# The ingestion lane's Enterprise Memory sink is selected by
# CF_MEMORY_BACKEND (default `cognee`, which adds a Cognee server on
# http://localhost:8000 and points the ingestion worker at it). Use
# CF_MEMORY_BACKEND=inmemory for a stack with no external memory service.
# See memory/select.sh and docs/connectors/sink_webhook.md.
#
# CF_WEBHOOK_SINK=1 additionally starts the webhook → Enterprise Memory
# receiver, which lets a webhook subscription feed the same sink. It needs
# CF_WEBHOOK_SINK_SECRET to match the subscription's secret; see
# docs/connectors/sink_webhook.md.
#
# The console lands on http://localhost:8091 and Keycloak on
# http://localhost:8380 (admin/admin). Seeded logins live in realm-cf.json
# (platform-admin, acme-user, beta-user). Tenants/bindings/connections live
# in Postgres and survive --fresh; only the IdP realm is re-imported.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
base="$here/docker-compose.yaml"
kc="$here/keycloak/docker-compose.keycloak.yaml"

compose_files=(-f "$base" -f "$kc")
# Appends the selected memory-backend override (Cognee by default) and sets
# $cf_memory_backend. Exits 2 on an unknown name.
# shellcheck source=memory/select.sh
source "$here/memory/select.sh"

profiles=(--profile temporal)
# CF_WEBHOOK_SINK=1 also starts the webhook → Enterprise Memory receiver
# (docs/connectors/sink_webhook.md option 1). Off by default: it is only useful once a
# subscription points at it, and it needs CF_WEBHOOK_SINK_SECRET.
cf_webhook_sink="${CF_WEBHOOK_SINK:-0}"
case "$cf_webhook_sink" in
  1 | true | yes | on) profiles+=(--profile webhook-sink) ;;
  *) cf_webhook_sink=0 ;;
esac

# --profile temporal pulls in the Temporal dev server + ingestion-worker
# (both gated behind that profile in the base compose so a plain `up` stays
# lean). The full-suite wrapper opts in on the operator's behalf.
compose() { docker compose "${compose_files[@]}" "${profiles[@]}" "$@"; }

fresh=0
for arg in "$@"; do
  case "$arg" in
    --fresh) fresh=1 ;;
    *) echo "unknown arg: $arg" >&2; exit 2 ;;
  esac
done

echo ">> stopping any existing stack"
compose down --remove-orphans

if [[ "$fresh" == "1" ]]; then
  echo ">> wiping Keycloak realm volume (forces realm-cf.json re-import)"
  docker volume rm local_keycloak_data >/dev/null 2>&1 || true
fi

echo ">> building + starting the full stack (base + keycloak override,"
echo "   memory backend: $cf_memory_backend)"
compose up -d --build

# Seed the dev Vault. Vault now uses file storage on a named volume, so
# secrets already survive a restart and this is a no-op rewrite in the common
# case. It still matters on a first boot or after `down -v`, and it is
# idempotent, so it runs unconditionally. Best-effort: a missing secrets file
# just skips (credential-free boot stays valid).
echo ">> seeding dev Vault with connector credentials"
"$here/fixtures/seed-vault.sh" || echo ">> WARN: vault seed failed (continuing)"

echo
echo ">> stack is up:"
echo "     console   http://localhost:8091"
echo "     keycloak  http://localhost:8380  (admin/admin)"
echo "     temporal  http://localhost:8233  (Web UI)"
if [[ "$cf_memory_backend" == "cognee" ]]; then
  echo "     cognee    http://localhost:8000/docs  (memory sink)"
  # Cognee's LLM is AWS Bedrock (Claude Opus 4.7). It needs either a Bedrock
  # API key or AWS credentials; without them documents still land, they just
  # never make it into the knowledge graph. Look in .env as well as the
  # environment — compose auto-loads that file, so credentials configured the
  # documented way are never exported in this shell.
  if [[ -z "${BEDROCK_API_KEY:-}" && -z "${AWS_ACCESS_KEY_ID:-}" ]] \
    && ! grep -qE '^\s*(BEDROCK_API_KEY|AWS_ACCESS_KEY_ID)=\S' "$here/.env" 2>/dev/null; then
    echo
    echo ">> NOTE: no Bedrock credentials found (BEDROCK_API_KEY or"
    echo "   AWS_ACCESS_KEY_ID/AWS_SECRET_ACCESS_KEY, in the environment or"
    echo "   deploy/local/.env — see .env.example). Cognee will store ingested"
    echo "   documents but cannot build the knowledge graph."
  fi
fi
if [[ "$cf_webhook_sink" != "0" ]]; then
  echo "     sink      http://ingestion-webhook-sink:8093/hooks/cf  (compose network only)"
  if [[ -z "${CF_WEBHOOK_SINK_SECRET:-}" ]] \
    && ! grep -qE '^\s*CF_WEBHOOK_SINK_SECRET=\S' "$here/.env" 2>/dev/null; then
    echo
    echo ">> NOTE: CF_WEBHOOK_SINK_SECRET is unset, so the webhook receiver will"
    echo "   refuse to boot. Set it in deploy/local/.env to the same value as the"
    echo "   subscription's secret — see docs/connectors/sink_webhook.md."
  fi
fi
echo
compose ps
