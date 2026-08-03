#!/usr/bin/env sh
# Register the SharePoint demo against a running local stack. Idempotent:
# safe to re-run.
#
# It does the things the rest of the harness does NOT do for you:
#   1. ensures the demo tenant exists                 (POST /v1/tenants)
#   2. ensures the sharepoint package is PUBLISHED     (via package-seeder;
#      skipped if already published)
#   3. seeds the Entra app client secret into the dev Vault at the path the
#      demo connection's ``vault://`` ref points to, and registers that
#      reference with the control plane so it shows up in the console's
#      Secrets section
#
# SharePoint has no unauthenticated path: the connector performs a
# Microsoft Entra client-credentials token exchange, so a CLIENT_SECRET is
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
#   CONNECTION          default sharepoint-demo    (the connection_id / name)
#   ENTRA_TENANT_ID     REQUIRED   (GUID or domain, e.g. contoso.onmicrosoft.com)
#   CLIENT_ID           REQUIRED   (Entra app registration id)
#   SITE_ID             optional   (falls back to its default drive)
#   DRIVE_ID            optional   (document library id; one of DRIVE/SITE needed)
#   PAGE_SIZE           default 100
#   PACKAGE_VERSION     default 0.1.0
#   CAPABILITY          default sync_documents     (instance default_capability)
#   CLIENT_SECRET           Entra app client secret (seeded into Vault)
#   CREATE_INSTANCE     optional; set to 1 to create the instance via the API
set -eu

CONTROL_PLANE_URL="${CONTROL_PLANE_URL:-http://localhost:8080}"
VAULT_ADDR="${VAULT_ADDR:-http://localhost:8200}"
VAULT_TOKEN="${VAULT_TOKEN:-cf-dev-token}"
TENANT="${TENANT:-dev}"
CONNECTION="${CONNECTION:-sharepoint-demo}"
ENTRA_TENANT_ID="${ENTRA_TENANT_ID:-}"
CLIENT_ID="${CLIENT_ID:-}"
SITE_ID="${SITE_ID:-}"
DRIVE_ID="${DRIVE_ID:-}"
PAGE_SIZE="${PAGE_SIZE:-100}"
PACKAGE_VERSION="${PACKAGE_VERSION:-0.1.0}"
CAPABILITY="${CAPABILITY:-sync_documents}"

if [ -z "${ENTRA_TENANT_ID}" ]; then
    echo "ERROR: ENTRA_TENANT_ID is required (export ENTRA_TENANT_ID=<guid or domain>)" >&2
    exit 2
fi
if [ -z "${CLIENT_ID}" ]; then
    echo "ERROR: CLIENT_ID is required (export CLIENT_ID=<entra app id>)" >&2
    exit 2
fi
if [ -z "${SITE_ID}" ] && [ -z "${DRIVE_ID}" ]; then
    echo "ERROR: one of SITE_ID or DRIVE_ID is required for drive-scoped capabilities" >&2
    exit 2
fi

# KV v2 path (no ``/data/`` here — that's the API read path); the
# connector's secret refs are vault://secret/data/<PATH>#<field>.
SECRET_PATH="tenants/${TENANT}/connectors/sharepoint/${CONNECTION}"
REF_CS="vault://secret/data/${SECRET_PATH}#client_secret"

echo "==> sharepoint demo register"
echo "    control plane : ${CONTROL_PLANE_URL}"
echo "    vault         : ${VAULT_ADDR}"
echo "    tenant        : ${TENANT}"
echo "    connection    : ${CONNECTION}"
echo "    entra tenant  : ${ENTRA_TENANT_ID}"
echo "    site/drive    : ${SITE_ID:-<none>} / ${DRIVE_ID:-<none>}"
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
# 2. Ensure the sharepoint package is PUBLISHED. In the default compose flow
#    the package-seeder (CF_SEED_SHAREPOINT=1) already did this on boot; only
#    publish if it's missing so this stays standalone-usable.
# ---------------------------------------------------------------------------
echo "==> checking sharepoint package ${PACKAGE_VERSION}"
pkg_code=$(curl -s -o /dev/null -w "%{http_code}" \
    "${CONTROL_PLANE_URL}/v1/packages/sharepoint/versions/${PACKAGE_VERSION}" || true)
if [ "${pkg_code}" = "200" ]; then
    echo "    package already published"
else
    echo "    publishing via package-seeder (uv run)"
    ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/../../../.." && pwd)"
    ( cd "${ROOT}" && CF_SEEDER_CONTROL_PLANE_URL="${CONTROL_PLANE_URL}" \
        CF_SEED_SHAREPOINT=1 \
        uv run --extra dev python -m package_seeder ) \
        || echo "    WARN: seeder run failed; publish the package manually"
fi

# ---------------------------------------------------------------------------
# 3. Seed the Entra client secret into Vault KV v2 (mount 'secret', dev
#    default) and register the secret reference with the control plane.
#    Skipped when no client secret is provided (nothing to run against yet).
# ---------------------------------------------------------------------------
if [ -n "${CLIENT_SECRET:-}" ]; then
    echo "==> seeding Vault secret at secret/${SECRET_PATH}"
    vault_code=$(curl -s -o /dev/null -w "%{http_code}" \
        -H "x-vault-token: ${VAULT_TOKEN}" \
        -H "content-type: application/json" \
        -X POST "${VAULT_ADDR}/v1/secret/data/${SECRET_PATH}" \
        -d "{\"data\":{\"client_secret\":\"${CLIENT_SECRET}\"}}" || true)
    case "${vault_code}" in
        200|204) echo "    secret written" ;;
        *)       echo "    WARN: unexpected status ${vault_code} writing Vault secret" ;;
    esac

    alias="sharepoint-${CONNECTION}-client_secret"
    ref_code=$(curl -s -o /dev/null -w "%{http_code}" \
        -H "content-type: application/json" \
        -H "x-cf-principal: spiffe://local/register-sh" \
        -X POST "${CONTROL_PLANE_URL}/v1/secrets/refs" \
        -d "{\"tenant_id\":\"${TENANT}\",\"alias\":\"${alias}\",\"uri\":\"${REF_CS}\"}" \
        || true)
    case "${ref_code}" in
        201) echo "    secret ref '${alias}' registered" ;;
        409) echo "    secret ref '${alias}' already registered" ;;
        *)   echo "    WARN: unexpected status ${ref_code} registering '${alias}'" ;;
    esac
else
    echo "==> no client secret provided — skipping Vault seed"
    echo "    (export CLIENT_SECRET to enable a live run)"
fi

# ---------------------------------------------------------------------------
# 4. Print the connection config to paste into the wizard (or create it).
# ---------------------------------------------------------------------------
CONFIG="{
  \"tenant_id\": \"${ENTRA_TENANT_ID}\",
  \"client_id\": \"${CLIENT_ID}\",
  \"page_size\": ${PAGE_SIZE},
  \"client_secret\": \"${REF_CS}\""
[ -n "${DRIVE_ID}" ] && CONFIG="${CONFIG},
  \"drive_id\": \"${DRIVE_ID}\""
[ -n "${SITE_ID}" ] && CONFIG="${CONFIG},
  \"site_id\": \"${SITE_ID}\""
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
  "package_name": "sharepoint",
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
echo "    sync_documents (delta) / list_sites / get_item"
