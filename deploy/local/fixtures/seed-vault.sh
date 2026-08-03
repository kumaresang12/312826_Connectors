#!/usr/bin/env bash
#
# Seed the dev Vault with the connector credentials for the live acme-eu and
# beta-us connections. Run automatically by up.sh after the stack is healthy,
# and safe to run standalone at any time:
#
#   ./deploy/local/fixtures/seed-vault.sh
#
# WHY: these connections are created by fixtures rather than by a human in the
# console, so nothing else would ever write their secrets. Vault itself now
# uses file storage on a named volume, so a plain restart no longer loses
# anything — you need this on a first boot, after `down -v`, or after wiping
# the vault_data volume. Idempotent.
#
# NOTE: this only covers the fixture connections listed below. Credentials you
# enter in the console wizard are written straight to Vault by the control
# plane and persist on the same volume; they are not mirrored here.
#
# Secret VALUES are read from a gitignored env file (never from this script):
#   deploy/local/fixtures/vault-secrets.local.env   (see .example template)
# Override the location with CF_VAULT_SECRETS_FILE. If the file is absent the
# script warns and exits 0 (a credential-free boot is still valid).
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

VAULT_ADDR="${VAULT_ADDR:-http://localhost:8200}"
VAULT_TOKEN="${VAULT_TOKEN:-cf-dev-token}"
SECRETS_FILE="${CF_VAULT_SECRETS_FILE:-$here/vault-secrets.local.env}"

if [[ ! -f "$SECRETS_FILE" ]]; then
  echo ">> seed-vault: no secrets file at $SECRETS_FILE — skipping"
  echo "   (cp fixtures/vault-secrets.local.env.example vault-secrets.local.env and fill it in)"
  exit 0
fi

# shellcheck disable=SC1090
set -a; source "$SECRETS_FILE"; set +a

# Wait for Vault to answer (it comes up healthy fast, but a fresh `up` may race).
echo ">> seed-vault: waiting for Vault at $VAULT_ADDR"
for _ in $(seq 1 30); do
  if curl -sf -o /dev/null "$VAULT_ADDR/v1/sys/health" 2>/dev/null; then break; fi
  sleep 1
done

# write <kv-path> <json-data>  — 200/204 = ok
write() {
  local path="$1" data="$2"
  local code
  code=$(curl -s -o /dev/null -w "%{http_code}" \
    -H "x-vault-token: $VAULT_TOKEN" -H "content-type: application/json" \
    -X POST "$VAULT_ADDR/v1/secret/data/$path" -d "{\"data\":$data}" || true)
  case "$code" in
    200|204) echo "   ok    $path" ;;
    *)       echo "   WARN  $path -> HTTP $code" ;;
  esac
}

# JSON-string-escape a value (handles quotes/backslashes in secrets).
jstr() { printf '%s' "$1" | python3 -c 'import json,sys; print(json.dumps(sys.stdin.read()))'; }

echo ">> seed-vault: writing connector secrets (acme-eu)"

# aws-s3 / acme-s3-accenture
if [[ -n "${CF_S3_ACCESS_KEY_ID:-}" && -n "${CF_S3_SECRET_ACCESS_KEY:-}" ]]; then
  write "tenants/acme-eu/connectors/aws-s3/acme-s3-accenture" \
    "{\"access_key_id\":$(jstr "$CF_S3_ACCESS_KEY_ID"),\"secret_access_key\":$(jstr "$CF_S3_SECRET_ACCESS_KEY")}"
else
  echo "   skip  aws-s3 (CF_S3_* unset)"
fi

# github / acme-bmadx
if [[ -n "${CF_GITHUB_BMADX_TOKEN:-}" ]]; then
  write "tenants/acme-eu/connectors/github/acme-bmadx" \
    "{\"token\":$(jstr "$CF_GITHUB_BMADX_TOKEN")}"
else
  echo "   skip  github/acme-bmadx (CF_GITHUB_BMADX_TOKEN unset)"
fi

# servicenow / acme-servicenow-dev
if [[ -n "${CF_SERVICENOW_PASSWORD:-}" ]]; then
  write "tenants/acme-eu/connectors/servicenow/acme-servicenow-dev" \
    "{\"password\":$(jstr "$CF_SERVICENOW_PASSWORD")}"
else
  echo "   skip  servicenow (CF_SERVICENOW_PASSWORD unset)"
fi

# aws-s3 / beta-s3  (beta-us)
if [[ -n "${CF_BETA_S3_ACCESS_KEY_ID:-}" && -n "${CF_BETA_S3_SECRET_ACCESS_KEY:-}" ]]; then
  write "tenants/beta-us/connectors/aws-s3/beta-s3" \
    "{\"access_key_id\":$(jstr "$CF_BETA_S3_ACCESS_KEY_ID"),\"secret_access_key\":$(jstr "$CF_BETA_S3_SECRET_ACCESS_KEY")}"
else
  echo "   skip  aws-s3/beta-s3 (CF_BETA_S3_* unset)"
fi

# github / beta-github  (beta-us)
if [[ -n "${CF_BETA_GITHUB_TOKEN:-}" ]]; then
  write "tenants/beta-us/connectors/github/beta-github" \
    "{\"token\":$(jstr "$CF_BETA_GITHUB_TOKEN")}"
else
  echo "   skip  github/beta-github (CF_BETA_GITHUB_TOKEN unset)"
fi

# servicenow / beta-servicenow  (beta-us)
if [[ -n "${CF_BETA_SERVICENOW_PASSWORD:-}" ]]; then
  write "tenants/beta-us/connectors/servicenow/beta-servicenow" \
    "{\"password\":$(jstr "$CF_BETA_SERVICENOW_PASSWORD")}"
else
  echo "   skip  servicenow/beta-servicenow (CF_BETA_SERVICENOW_PASSWORD unset)"
fi

echo ">> seed-vault: done"
