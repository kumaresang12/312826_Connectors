#!/usr/bin/env sh
# Register the ServiceNow demo against a running local stack. Idempotent:
# safe to re-run.
#
# It does the things the rest of the harness does NOT do for you:
#   1. ensures the demo tenant exists                 (POST /v1/tenants)
#   2. ensures the servicenow package is PUBLISHED     (via package-seeder;
#      skipped if already published)
#   3. seeds the OAuth client secret (+ optional password) into the dev
#      Vault at the path the demo connection's ``vault://`` refs point to,
#      and registers those references with the control plane so they show
#      up in the console's Secrets section
#
# ServiceNow has no unauthenticated path: the connector performs an OAuth2
# client-credentials (or password) token exchange, so a CLIENT_SECRET is
# required. Provide it via env — it is NEVER written into this file or
# committed.
#
# Creating the connector *instance* itself is left to the console
# create-connection wizard; the exact config JSON to paste is printed at
# the end. Set CREATE_INSTANCE=1 to also create it via the API here.
#
# Env knobs (localhost defaults; secrets have NO default):
#   CONTROL_PLANE_URL   default http://localhost:8080
#   VAULT_ADDR          default http://localhost:8200
#   VAULT_TOKEN         default cf-dev-token
#   TENANT              default dev                (matches the wizard default)
#   CONNECTION          default servicenow-demo    (the connection_id / name)
#   INSTANCE_URL        REQUIRED   (https://dev12345.service-now.com)
#   CLIENT_ID           REQUIRED   (OAuth application client id)
#   GRANT_TYPE          default client_credentials (or 'password')
#   USERNAME            optional   (for the password grant)
#   DEFAULT_TABLE       default incident
#   PAGE_SIZE           default 100
#   PACKAGE_VERSION     default 0.1.0
#   CAPABILITY          default list_incidents     (instance default_capability)
#   CLIENT_SECRET           OAuth client secret (seeded into Vault)
#   SNOW_PASSWORD           optional user password (password grant; Vault)
#   CREATE_INSTANCE     optional; set to 1 to create the instance via the API
set -eu

CONTROL_PLANE_URL="${CONTROL_PLANE_URL:-http://localhost:8080}"
VAULT_ADDR="${VAULT_ADDR:-http://localhost:8200}"
VAULT_TOKEN="${VAULT_TOKEN:-cf-dev-token}"
TENANT="${TENANT:-dev}"
CONNECTION="${CONNECTION:-servicenow-demo}"
INSTANCE_URL="${INSTANCE_URL:-}"
CLIENT_ID="${CLIENT_ID:-}"
GRANT_TYPE="${GRANT_TYPE:-client_credentials}"
USERNAME="${USERNAME:-}"
DEFAULT_TABLE="${DEFAULT_TABLE:-incident}"
PAGE_SIZE="${PAGE_SIZE:-100}"
PACKAGE_VERSION="${PACKAGE_VERSION:-0.1.0}"
CAPABILITY="${CAPABILITY:-list_incidents}"

if [ -z "${INSTANCE_URL}" ]; then
    echo "ERROR: INSTANCE_URL is required (export INSTANCE_URL=https://dev12345.service-now.com)" >&2
    exit 2
fi
if [ -z "${CLIENT_ID}" ]; then
    echo "ERROR: CLIENT_ID is required (export CLIENT_ID=<oauth client id>)" >&2
    exit 2
fi

# KV v2 path (no ``/data/`` here — that's the API read path); the
# connector's secret refs are vault://secret/data/<PATH>#<field>.
SECRET_PATH="tenants/${TENANT}/connectors/servicenow/${CONNECTION}"
REF_CS="vault://secret/data/${SECRET_PATH}#client_secret"
REF_PW="vault://secret/data/${SECRET_PATH}#password"

echo "==> servicenow demo register"
echo "    control plane : ${CONTROL_PLANE_URL}"
echo "    vault         : ${VAULT_ADDR}"
echo "    tenant        : ${TENANT}"
echo "    connection    : ${CONNECTION}"
echo "    instance      : ${INSTANCE_URL}"
echo "    grant_type    : ${GRANT_TYPE}"
echo "    auth          : $([ -n "${CLIENT_SECRET:-}" ] && echo 'client secret provided' || echo 'MISSING (seed skipped)')"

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
# 2. Ensure the servicenow package is PUBLISHED. In the default compose flow
#    the package-seeder (CF_SEED_SERVICENOW=1) already did this on boot; only
#    publish if it's missing so this stays standalone-usable.
# ---------------------------------------------------------------------------
echo "==> checking servicenow package ${PACKAGE_VERSION}"
pkg_code=$(curl -s -o /dev/null -w "%{http_code}" \
    "${CONTROL_PLANE_URL}/v1/packages/servicenow/versions/${PACKAGE_VERSION}" || true)
if [ "${pkg_code}" = "200" ]; then
    echo "    package already published"
else
    echo "    publishing via package-seeder (uv run)"
    ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/../../../.." && pwd)"
    ( cd "${ROOT}" && CF_SEEDER_CONTROL_PLANE_URL="${CONTROL_PLANE_URL}" \
        CF_SEED_SERVICENOW=1 \
        uv run --extra dev python -m package_seeder ) \
        || echo "    WARN: seeder run failed; publish the package manually"
fi

# ---------------------------------------------------------------------------
# 3. Seed the OAuth secret(s) into Vault KV v2 (mount 'secret', dev default)
#    and register the secret references with the control plane. Skipped when
#    no client secret is provided (nothing to run against yet).
# ---------------------------------------------------------------------------
if [ -n "${CLIENT_SECRET:-}" ]; then
    echo "==> seeding Vault secret at secret/${SECRET_PATH}"
    DATA="{\"client_secret\":\"${CLIENT_SECRET}\""
    [ -n "${SNOW_PASSWORD:-}" ] && DATA="${DATA},\"password\":\"${SNOW_PASSWORD}\""
    DATA="${DATA}}"

    vault_code=$(curl -s -o /dev/null -w "%{http_code}" \
        -H "x-vault-token: ${VAULT_TOKEN}" \
        -H "content-type: application/json" \
        -X POST "${VAULT_ADDR}/v1/secret/data/${SECRET_PATH}" \
        -d "{\"data\":${DATA}}" || true)
    case "${vault_code}" in
        200|204) echo "    secret written" ;;
        *)       echo "    WARN: unexpected status ${vault_code} writing Vault secret" ;;
    esac

    for pair in \
        "client_secret=${REF_CS}" \
        "$([ -n "${SNOW_PASSWORD:-}" ] && echo "password=${REF_PW}")"
    do
        [ -z "${pair}" ] && continue
        field="${pair%%=*}"
        uri="${pair#*=}"
        alias="servicenow-${CONNECTION}-${field}"
        ref_code=$(curl -s -o /dev/null -w "%{http_code}" \
            -H "content-type: application/json" \
            -H "x-cf-principal: spiffe://local/register-sh" \
            -X POST "${CONTROL_PLANE_URL}/v1/secrets/refs" \
            -d "{\"tenant_id\":\"${TENANT}\",\"alias\":\"${alias}\",\"uri\":\"${uri}\"}" \
            || true)
        case "${ref_code}" in
            201) echo "    secret ref '${alias}' registered" ;;
            409) echo "    secret ref '${alias}' already registered" ;;
            *)   echo "    WARN: unexpected status ${ref_code} registering '${alias}'" ;;
        esac
    done
else
    echo "==> no client secret provided — skipping Vault seed"
    echo "    (export CLIENT_SECRET [/ SNOW_PASSWORD] to enable a live run)"
fi

# ---------------------------------------------------------------------------
# 4. Print the connection config to paste into the wizard (or create it).
# ---------------------------------------------------------------------------
CONFIG="{
  \"instance_url\": \"${INSTANCE_URL}\",
  \"client_id\": \"${CLIENT_ID}\",
  \"grant_type\": \"${GRANT_TYPE}\",
  \"default_table\": \"${DEFAULT_TABLE}\",
  \"page_size\": ${PAGE_SIZE},
  \"client_secret\": \"${REF_CS}\""
if [ "${GRANT_TYPE}" = "password" ]; then
    CONFIG="${CONFIG},
  \"username\": \"${USERNAME}\",
  \"password\": \"${REF_PW}\""
fi
CONFIG="${CONFIG}
}"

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
  "package_name": "servicenow",
  "package_version": "${PACKAGE_VERSION}",
  "default_capability": "${CAPABILITY}",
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
echo "==> done. Trigger a run with the '${CAPABILITY}' capability, e.g.:"
echo "    list_incidents / list_changes / get_record / sync_kb (incremental)"
