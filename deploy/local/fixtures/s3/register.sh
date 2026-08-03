#!/usr/bin/env sh
# Register the AWS S3 demo against a running local stack. Idempotent:
# safe to re-run.
#
# It does the things the rest of the harness does NOT do for you:
#   1. ensures the demo tenant exists                 (POST /v1/tenants)
#   2. ensures the aws-s3 package is PUBLISHED         (POST /v1/packages
#      via the package-seeder; skipped if already published)
#   3. seeds the base AWS credentials (+ external id) into the dev Vault
#      at the path the demo connection's ``vault://`` secret refs point to,
#      and registers those references with the control plane so they show
#      up in the console's Secrets section
#
# Unlike github, S3 has no unauthenticated path: the connector needs base
# credentials to call sts:AssumeRole (or to read directly when ROLE_ARN is
# unset). Provide them via env — they are NEVER written into this file or
# committed. The role ARN + external id implement the standard cross-account
# "assume-role with external id" access pattern.
#
# Creating the connector *instance* itself is left to the console
# create-connection wizard; the exact config JSON to paste is printed at
# the end. Set CREATE_INSTANCE=1 to also create it via the API here.
#
# Env knobs (localhost defaults; secrets have NO default):
#   CONTROL_PLANE_URL   default http://localhost:8080
#   VAULT_ADDR          default http://localhost:8200
#   VAULT_TOKEN         default cf-dev-token
#   TENANT              default dev             (matches the wizard default)
#   CONNECTION          default aws-s3-demo     (the connection_id / name)
#   REGION              default eu-west-2
#   BUCKET              REQUIRED                (target bucket)
#   PREFIX              default ingest/         (key prefix to scope listing)
#   ROLE_ARN            optional                (arn:aws:iam::…:role/…)
#   ROLE_SESSION_NAME   default cf-s3-connector
#   PACKAGE_VERSION     default 0.1.0
#   CAPABILITY          default sync_objects    (instance default_capability)
#   AWS_ACCESS_KEY_ID       base access key (seeded into Vault)
#   AWS_SECRET_ACCESS_KEY   base secret key (seeded into Vault)
#   AWS_SESSION_TOKEN       optional base session token
#   EXTERNAL_ID             optional; presented on sts:AssumeRole
#   CREATE_INSTANCE     optional; set to 1 to create the instance via the API
set -eu

CONTROL_PLANE_URL="${CONTROL_PLANE_URL:-http://localhost:8080}"
VAULT_ADDR="${VAULT_ADDR:-http://localhost:8200}"
VAULT_TOKEN="${VAULT_TOKEN:-cf-dev-token}"
TENANT="${TENANT:-dev}"
CONNECTION="${CONNECTION:-aws-s3-demo}"
REGION="${REGION:-eu-west-2}"
BUCKET="${BUCKET:-}"
PREFIX="${PREFIX:-ingest/}"
ROLE_ARN="${ROLE_ARN:-}"
ROLE_SESSION_NAME="${ROLE_SESSION_NAME:-cf-s3-connector}"
PACKAGE_VERSION="${PACKAGE_VERSION:-0.1.0}"
CAPABILITY="${CAPABILITY:-sync_objects}"

if [ -z "${BUCKET}" ]; then
    echo "ERROR: BUCKET is required (export BUCKET=<your-bucket>)" >&2
    exit 2
fi

# KV v2 path (no ``/data/`` here — that's the API read path); the
# connector's secret refs are vault://secret/data/<PATH>#<field>.
SECRET_PATH="tenants/${TENANT}/connectors/aws-s3/${CONNECTION}"
REF_AK="vault://secret/data/${SECRET_PATH}#access_key_id"
REF_SK="vault://secret/data/${SECRET_PATH}#secret_access_key"
REF_XID="vault://secret/data/${SECRET_PATH}#external_id"
REF_ST="vault://secret/data/${SECRET_PATH}#session_token"

echo "==> aws-s3 demo register"
echo "    control plane : ${CONTROL_PLANE_URL}"
echo "    vault         : ${VAULT_ADDR}"
echo "    tenant        : ${TENANT}"
echo "    connection    : ${CONNECTION}"
echo "    bucket/prefix : s3://${BUCKET}/${PREFIX}"
echo "    region        : ${REGION}"
echo "    role_arn      : ${ROLE_ARN:-<none — using base creds directly>}"
echo "    auth          : $([ -n "${AWS_ACCESS_KEY_ID:-}" ] && echo 'base creds provided' || echo 'MISSING (seed skipped)')"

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
# 2. Ensure the aws-s3 package is PUBLISHED. In the default compose flow the
#    package-seeder (CF_SEED_S3=1) already did this on boot; only publish if
#    it's missing so this stays standalone-usable.
# ---------------------------------------------------------------------------
echo "==> checking aws-s3 package ${PACKAGE_VERSION}"
pkg_code=$(curl -s -o /dev/null -w "%{http_code}" \
    "${CONTROL_PLANE_URL}/v1/packages/aws-s3/versions/${PACKAGE_VERSION}" || true)
if [ "${pkg_code}" = "200" ]; then
    echo "    package already published"
else
    echo "    publishing via package-seeder (uv run)"
    ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/../../../.." && pwd)"
    ( cd "${ROOT}" && CF_SEEDER_CONTROL_PLANE_URL="${CONTROL_PLANE_URL}" \
        CF_SEED_S3=1 \
        uv run --extra dev python -m package_seeder ) \
        || echo "    WARN: seeder run failed; publish the package manually"
fi

# ---------------------------------------------------------------------------
# 3. Seed the base AWS credentials into Vault KV v2 (mount 'secret', dev
#    default) and register the secret references with the control plane.
#    Skipped when no base creds are provided (nothing to run against yet).
# ---------------------------------------------------------------------------
if [ -n "${AWS_ACCESS_KEY_ID:-}" ] && [ -n "${AWS_SECRET_ACCESS_KEY:-}" ]; then
    echo "==> seeding Vault secret at secret/${SECRET_PATH}"
    # Build the KV data object. Only include optional fields when set.
    DATA="{\"access_key_id\":\"${AWS_ACCESS_KEY_ID}\",\"secret_access_key\":\"${AWS_SECRET_ACCESS_KEY}\""
    [ -n "${EXTERNAL_ID:-}" ] && DATA="${DATA},\"external_id\":\"${EXTERNAL_ID}\""
    [ -n "${AWS_SESSION_TOKEN:-}" ] && DATA="${DATA},\"session_token\":\"${AWS_SESSION_TOKEN}\""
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

    # Register a secret ref per field so they surface in the console.
    for pair in \
        "access_key_id=${REF_AK}" \
        "secret_access_key=${REF_SK}" \
        "$([ -n "${EXTERNAL_ID:-}" ] && echo "external_id=${REF_XID}")" \
        "$([ -n "${AWS_SESSION_TOKEN:-}" ] && echo "session_token=${REF_ST}")"
    do
        [ -z "${pair}" ] && continue
        field="${pair%%=*}"
        uri="${pair#*=}"
        alias="aws-s3-${CONNECTION}-${field}"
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
    echo "==> no base creds provided — skipping Vault seed"
    echo "    (export AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY [/ EXTERNAL_ID]"
    echo "     to enable a live run)"
fi

# ---------------------------------------------------------------------------
# 4. Print the connection config to paste into the wizard (or create it).
#    Built dynamically: role_arn/external_id only when a role is assumed;
#    session_token only when pre-vended temporary creds are used. The
#    create-connection flow moves any vault:// value into secret_refs.
# ---------------------------------------------------------------------------
CONFIG="{
  \"region\": \"${REGION}\",
  \"bucket\": \"${BUCKET}\",
  \"prefix\": \"${PREFIX}\",
  \"role_session_name\": \"${ROLE_SESSION_NAME}\",
  \"access_key_id\": \"${REF_AK}\",
  \"secret_access_key\": \"${REF_SK}\""
if [ -n "${ROLE_ARN}" ]; then
    CONFIG="${CONFIG},
  \"role_arn\": \"${ROLE_ARN}\""
    [ -n "${EXTERNAL_ID:-}" ] && CONFIG="${CONFIG},
  \"external_id\": \"${REF_XID}\""
fi
[ -n "${AWS_SESSION_TOKEN:-}" ] && CONFIG="${CONFIG},
  \"session_token\": \"${REF_ST}\""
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
  "package_name": "aws-s3",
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
echo "    sync_objects (incremental) / list_objects / get_object"
