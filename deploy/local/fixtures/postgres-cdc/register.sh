#!/usr/bin/env sh
# Register the postgres-cdc demo (Part C / I1) against a running local
# stack. Idempotent: safe to re-run.
#
# It does the three things the rest of the harness does NOT do for you:
#   1. ensures the demo tenant exists              (POST /v1/tenants)
#   2. ensures the postgres-cdc package is PUBLISHED (POST /v1/packages
#      via the package-seeder; skipped if already published)
#   3. seeds the DB password into the dev Vault at the path the demo
#      connection's ``vault://`` secret ref points to
#
# Creating the connector *instance* itself is left to the console
# create-connection wizard (see docs/runbooks/demo-postgres-cdc.md); the
# exact config JSON to paste is printed at the end. Set CREATE_INSTANCE=1
# to also create it via the API here.
#
# Env knobs (all have sane localhost defaults):
#   CONTROL_PLANE_URL  default http://localhost:8080
#   VAULT_ADDR         default http://localhost:8200
#   VAULT_TOKEN        default cf-dev-token
#   TENANT             default dev          (matches the wizard default)
#   CONNECTION         default demo-orders  (the connection_id / instance name)
#   DB_PASSWORD        default demo         (must match seed.sql's cf_repl pw)
set -eu

CONTROL_PLANE_URL="${CONTROL_PLANE_URL:-http://localhost:8080}"
VAULT_ADDR="${VAULT_ADDR:-http://localhost:8200}"
VAULT_TOKEN="${VAULT_TOKEN:-cf-dev-token}"
TENANT="${TENANT:-dev}"
CONNECTION="${CONNECTION:-demo-orders}"
DB_PASSWORD="${DB_PASSWORD:-demo}"

# KV v2 path (no ``/data/`` here — that's the API read path); the
# connector's secret ref is vault://secret/data/<PATH>#password.
SECRET_PATH="tenants/${TENANT}/connectors/postgres-cdc/${CONNECTION}"
SECRET_REF="vault://secret/data/${SECRET_PATH}#password"

echo "==> postgres-cdc demo register"
echo "    control plane : ${CONTROL_PLANE_URL}"
echo "    vault         : ${VAULT_ADDR}"
echo "    tenant        : ${TENANT}"
echo "    connection    : ${CONNECTION}"

# ---------------------------------------------------------------------------
# 1. Ensure the demo tenant. 201 (created) and 409 (exists) are both fine.
# ---------------------------------------------------------------------------
echo "==> ensuring tenant '${TENANT}'"
code=$(curl -s -o /dev/null -w "%{http_code}" \
    -H "content-type: application/json" \
    -H "x-cf-principal: spiffe://local/register-sh" \
    -X POST "${CONTROL_PLANE_URL}/v1/tenants" \
    -d "{\"id\":\"${TENANT}\",\"display_name\":\"${TENANT}\"}" || true)
case "${code}" in
    201) echo "    tenant created" ;;
    409) echo "    tenant already exists" ;;
    *)   echo "    WARN: unexpected status ${code} creating tenant (continuing)" ;;
esac

# ---------------------------------------------------------------------------
# 2. Ensure the postgres-cdc package is PUBLISHED. In the default compose
#    flow the package-seeder (CF_SEED_POSTGRES_CDC=1) already did this on
#    boot; only publish if it's missing so this stays standalone-usable.
# ---------------------------------------------------------------------------
echo "==> checking postgres-cdc package"
pkg_code=$(curl -s -o /dev/null -w "%{http_code}" \
    "${CONTROL_PLANE_URL}/v1/packages/postgres-cdc/versions/0.1.0" || true)
if [ "${pkg_code}" = "200" ]; then
    echo "    package already published"
else
    echo "    publishing via package-seeder (uv run)"
    ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/../../../.." && pwd)"
    ( cd "${ROOT}" && CF_SEEDER_CONTROL_PLANE_URL="${CONTROL_PLANE_URL}" \
        CF_SEED_POSTGRES_CDC=1 \
        uv run --extra dev python -m package_seeder ) \
        || echo "    WARN: seeder run failed; publish the package manually"
fi

# ---------------------------------------------------------------------------
# 3. Seed the DB password into Vault KV v2 (mount 'secret', dev default).
# ---------------------------------------------------------------------------
echo "==> seeding Vault secret at secret/${SECRET_PATH}"
vault_code=$(curl -s -o /dev/null -w "%{http_code}" \
    -H "x-vault-token: ${VAULT_TOKEN}" \
    -H "content-type: application/json" \
    -X POST "${VAULT_ADDR}/v1/secret/data/${SECRET_PATH}" \
    -d "{\"data\":{\"password\":\"${DB_PASSWORD}\"}}" || true)
case "${vault_code}" in
    200|204) echo "    secret written" ;;
    *)       echo "    WARN: unexpected status ${vault_code} writing Vault secret" ;;
esac

# ---------------------------------------------------------------------------
# 3b. Register the secret *reference* with the control plane so it shows up
#     in the console's Secrets section. This is metadata only (tenant +
#     alias + vault:// URI) — the value stays in Vault, resolved by the
#     runtime at execution time. Writing to Vault (step 3) is what the
#     connector needs to *run*; registering the ref here is what makes it
#     *visible* to operators. 201 (created) and 409 (exists) are both fine.
# ---------------------------------------------------------------------------
SECRET_ALIAS="postgres-cdc-${CONNECTION}-password"
echo "==> registering secret ref '${SECRET_ALIAS}' with the control plane"
ref_code=$(curl -s -o /dev/null -w "%{http_code}" \
    -H "content-type: application/json" \
    -H "x-cf-principal: spiffe://local/register-sh" \
    -X POST "${CONTROL_PLANE_URL}/v1/secrets/refs" \
    -d "{\"tenant_id\":\"${TENANT}\",\"alias\":\"${SECRET_ALIAS}\",\"uri\":\"${SECRET_REF}\"}" \
    || true)
case "${ref_code}" in
    201) echo "    secret ref registered" ;;
    409) echo "    secret ref already registered" ;;
    *)   echo "    WARN: unexpected status ${ref_code} registering secret ref" ;;
esac

# ---------------------------------------------------------------------------
# 4. Print the connection config to paste into the wizard (or create it).
# ---------------------------------------------------------------------------
CONFIG=$(cat <<JSON
{
  "host": "demo-postgres",
  "port": 5432,
  "database": "demo",
  "user": "cf_repl",
  "slot_name": "demo_slot",
  "publication": "demo_pub",
  "streams": ["demo.orders"],
  "password": "${SECRET_REF}"
}
JSON
)

echo ""
echo "==> connection config (paste into the create-connection wizard):"
echo "${CONFIG}"

if [ "${CREATE_INSTANCE:-0}" = "1" ]; then
    echo ""
    echo "==> creating instance '${CONNECTION}' via the API"
    body=$(cat <<JSON
{
  "name": "${CONNECTION}",
  "tenant_id": "${TENANT}",
  "package_name": "postgres-cdc",
  "package_version": "0.1.0",
  "config": ${CONFIG}
}
JSON
)
    curl -s -H "content-type: application/json" \
        -H "x-cf-principal: spiffe://local/register-sh" \
        -X POST "${CONTROL_PLANE_URL}/v1/connectors" -d "${body}" \
        && echo "" && echo "    instance created"
fi

echo ""
echo "==> done. Trigger a run with the 'stream_changes' capability, then"
echo "    INSERT into demo.orders and watch the run's change events."
