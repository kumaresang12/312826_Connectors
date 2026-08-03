#!/usr/bin/env sh
# Register the github demo against a running local stack. Idempotent:
# safe to re-run.
#
# It does the things the rest of the harness does NOT do for you:
#   1. ensures the demo tenant exists                 (POST /v1/tenants)
#   2. ensures the github package is PUBLISHED         (POST /v1/packages
#      via the package-seeder; skipped if already published)
#   3. (optional) seeds a PAT into the dev Vault at the path the demo
#      connection's ``vault://`` secret ref points to, and registers the
#      secret *reference* with the control plane so it shows up in the
#      console's Secrets section
#
# The github connector auth is OPTIONAL: with no token it reads public
# repos unauthenticated; provide GITHUB_TOKEN to run authenticated (higher
# rate limits + private repos).
#
# Creating the connector *instance* itself is left to the console
# create-connection wizard; the exact config JSON to paste is printed at
# the end. Set CREATE_INSTANCE=1 to also create it via the API here.
#
# Env knobs (all have sane localhost defaults):
#   CONTROL_PLANE_URL  default http://localhost:8080
#   VAULT_ADDR         default http://localhost:8200
#   VAULT_TOKEN        default cf-dev-token
#   TENANT             default dev             (matches the wizard default)
#   CONNECTION         default github-demo     (the connection_id / name)
#   OWNER              default octocat         (repo owner / org)
#   REPO               default hello-world     (repo name)
#   PACKAGE_VERSION    default 0.2.0
#   CAPABILITY         default list_issues     (instance default_capability)
#   GITHUB_TOKEN       optional; when set, seeds Vault + uses a secret ref
#   CREATE_INSTANCE    optional; set to 1 to create the instance via the API
set -eu

CONTROL_PLANE_URL="${CONTROL_PLANE_URL:-http://localhost:8080}"
VAULT_ADDR="${VAULT_ADDR:-http://localhost:8200}"
VAULT_TOKEN="${VAULT_TOKEN:-cf-dev-token}"
TENANT="${TENANT:-dev}"
CONNECTION="${CONNECTION:-github-demo}"
OWNER="${OWNER:-octocat}"
REPO="${REPO:-hello-world}"
PACKAGE_VERSION="${PACKAGE_VERSION:-0.2.0}"
CAPABILITY="${CAPABILITY:-list_issues}"

# KV v2 path (no ``/data/`` here — that's the API read path); the
# connector's secret ref is vault://secret/data/<PATH>#token.
SECRET_PATH="tenants/${TENANT}/connectors/github/${CONNECTION}"
SECRET_REF="vault://secret/data/${SECRET_PATH}#token"

echo "==> github demo register"
echo "    control plane : ${CONTROL_PLANE_URL}"
echo "    vault         : ${VAULT_ADDR}"
echo "    tenant        : ${TENANT}"
echo "    connection    : ${CONNECTION}"
echo "    repository    : ${OWNER}/${REPO}"
echo "    auth          : $([ -n "${GITHUB_TOKEN:-}" ] && echo 'PAT (authenticated)' || echo 'none (public)')"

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
# 2. Ensure the github package is PUBLISHED. In the default compose flow the
#    package-seeder (CF_SEED_GITHUB=1) already did this on boot; only publish
#    if it's missing so this stays standalone-usable.
# ---------------------------------------------------------------------------
echo "==> checking github package ${PACKAGE_VERSION}"
pkg_code=$(curl -s -o /dev/null -w "%{http_code}" \
    "${CONTROL_PLANE_URL}/v1/packages/github/versions/${PACKAGE_VERSION}" || true)
if [ "${pkg_code}" = "200" ]; then
    echo "    package already published"
else
    echo "    publishing via package-seeder (uv run)"
    ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/../../../.." && pwd)"
    ( cd "${ROOT}" && CF_SEEDER_CONTROL_PLANE_URL="${CONTROL_PLANE_URL}" \
        CF_SEED_GITHUB=1 \
        uv run --extra dev python -m package_seeder ) \
        || echo "    WARN: seeder run failed; publish the package manually"
fi

# ---------------------------------------------------------------------------
# 3. (Optional) seed the PAT into Vault KV v2 (mount 'secret', dev default)
#    and register the secret reference with the control plane.
# ---------------------------------------------------------------------------
if [ -n "${GITHUB_TOKEN:-}" ]; then
    echo "==> seeding Vault secret at secret/${SECRET_PATH}"
    vault_code=$(curl -s -o /dev/null -w "%{http_code}" \
        -H "x-vault-token: ${VAULT_TOKEN}" \
        -H "content-type: application/json" \
        -X POST "${VAULT_ADDR}/v1/secret/data/${SECRET_PATH}" \
        -d "{\"data\":{\"token\":\"${GITHUB_TOKEN}\"}}" || true)
    case "${vault_code}" in
        200|204) echo "    secret written" ;;
        *)       echo "    WARN: unexpected status ${vault_code} writing Vault secret" ;;
    esac

    SECRET_ALIAS="github-${CONNECTION}-token"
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
fi

# ---------------------------------------------------------------------------
# 4. Print the connection config to paste into the wizard (or create it).
#    The 'token' line is only included when a PAT was provided; the
#    create-connection flow moves any vault:// value into secret_refs.
# ---------------------------------------------------------------------------
if [ -n "${GITHUB_TOKEN:-}" ]; then
    CONFIG=$(cat <<JSON
{
  "owner": "${OWNER}",
  "repo": "${REPO}",
  "token": "${SECRET_REF}"
}
JSON
)
else
    CONFIG=$(cat <<JSON
{
  "owner": "${OWNER}",
  "repo": "${REPO}"
}
JSON
)
fi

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
  "package_name": "github",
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
echo "    list_issues / list_pull_requests / list_commits / get_repo / get_issue"
