#!/usr/bin/env bash
#
# End-to-end proof for the auth & tenant-isolation roadmap against a REAL
# Keycloak (docs/architecture/auth_pcid_like_flow.md §9). It exercises the load-bearing
# claims of Phases 1, 2 and 4:
#
#   * Phase 1  — the control plane verifies a real Keycloak JWT (no token
#                and a garbage token are both rejected 401).
#   * Phase 2  — the tenant is taken from the token's cf_tenant claim, a
#                cross-tenant read/write is denied (403), and RBAC gates a
#                mutation (secrets:write) until the caller is bound to a role.
#   * Phase 4  — the /v1/auth/token broker actually round-trips to Keycloak
#                (a bogus auth code comes back 401 from the IdP via us).
#
# It needs two running pieces (see PREREQS below): Keycloak (with the `cf`
# realm imported) and a keycloak-mode control-plane. Everything else is
# created by this script using tokens it mints itself.
#
# ---------------------------------------------------------------------------
# PREREQS — bring these up first (from the repo root):
#
#   # 1) Keycloak with the cf realm (host port 8380):
#   docker compose -f deploy/local/docker-compose.yaml up -d keycloak
#
#   # 2) A keycloak-mode control-plane on the host (in-memory repo; no DB /
#   #    seeders needed for this proof). Issuer is pinned to the host URL so
#   #    the token this script mints validates identically:
#   CF_CONTROL_AUTH_MODE=keycloak \
#   CF_CONTROL_KEYCLOAK_ISSUER=http://localhost:8380/realms/cf \
#   CF_CONTROL_KEYCLOAK_AUDIENCE=cf-control \
#   CF_CONTROL_KEYCLOAK_CLIENT_ID=cf-console \
#   CF_CONTROL_KEYCLOAK_CLIENT_SECRET=cf-console-secret \
#     .venv/bin/python -m uvicorn control_plane_api.app:create_app \
#       --factory --host 0.0.0.0 --port 8080
#
#   # 3) Run this script:
#   deploy/local/keycloak/e2e.sh
# ---------------------------------------------------------------------------

set -euo pipefail

KC_URL="${KC_URL:-http://localhost:8380}"
REALM="${REALM:-cf}"
CONTROL_URL="${CONTROL_URL:-http://localhost:8080}"
TOKEN_ENDPOINT="$KC_URL/realms/$REALM/protocol/openid-connect/token"

# Fixed by the realm import (deploy/local/keycloak/realm-cf.json).
ADMIN_CLIENT="cf-admin";   ADMIN_SECRET="cf-admin-secret"
USER_CLIENT="cf-console";  USER_SECRET="cf-console-secret"
ADMIN_USER="platform-admin"; ADMIN_PASS="admin123"
TENANT_USER="acme-user";     TENANT_PASS="acme123"
TENANT_A="acme-eu"           # acme-user's cf_tenant claim
TENANT_B="beta-us"           # a foreign tenant

pass=0; fail=0
ok()  { printf '  \033[32mPASS\033[0m  %s\n' "$1"; pass=$((pass+1)); }
bad() { printf '  \033[31mFAIL\033[0m  %s\n' "$1"; fail=$((fail+1)); }
hdr() { printf '\n\033[1m== %s ==\033[0m\n' "$1"; }
need(){ command -v "$1" >/dev/null 2>&1 || { echo "missing dependency: $1" >&2; exit 2; }; }

need curl; need jq; need python3

# ---------------------------------------------------------------------------
# Wait for Keycloak's realm discovery document.
# ---------------------------------------------------------------------------
hdr "Waiting for Keycloak ($KC_URL, realm '$REALM')"
for i in $(seq 1 90); do
  if curl -fsS "$KC_URL/realms/$REALM/.well-known/openid-configuration" >/dev/null 2>&1; then
    echo "    realm '$REALM' is ready"; break
  fi
  [ "$i" = 90 ] && { echo "Keycloak realm not ready after 180s" >&2; exit 3; }
  sleep 2
done

# ---------------------------------------------------------------------------
# Helpers.
# ---------------------------------------------------------------------------
get_token() { # client_id client_secret username password [scope]
  curl -fsS -X POST "$TOKEN_ENDPOINT" \
    -d grant_type=password \
    -d client_id="$1" -d client_secret="$2" \
    -d username="$3" -d password="$4" \
    -d scope="${5:-openid}" | jq -r '.access_token'
}

jwt_claim() { # token claim
  python3 - "$1" "$2" <<'PY'
import base64, json, sys
tok, claim = sys.argv[1], sys.argv[2]
part = tok.split('.')[1]
part += '=' * (-len(part) % 4)
data = json.loads(base64.urlsafe_b64decode(part))
val = data.get(claim, '')
print(' '.join(val) if isinstance(val, list) else val)
PY
}

# req METHOD URL [--tok T] [--json J] [--hdr 'K: V'] -> prints HTTP status code
req() {
  local method="$1" url="$2"; shift 2
  local -a args=(-s -o /dev/null -w '%{http_code}' -X "$method" "$url")
  while [ $# -gt 0 ]; do
    case "$1" in
      --tok)  [ -n "$2" ] && args+=(-H "Authorization: Bearer $2"); shift 2;;
      --json) args+=(-H "Content-Type: application/json" --data "$2"); shift 2;;
      --hdr)  args+=(-H "$2"); shift 2;;
      *) shift;;
    esac
  done
  curl "${args[@]}"
}

# ---------------------------------------------------------------------------
# Acquire real tokens.
# ---------------------------------------------------------------------------
hdr "Minting real Keycloak tokens"
ADMIN_TOKEN="$(get_token "$ADMIN_CLIENT" "$ADMIN_SECRET" "$ADMIN_USER" "$ADMIN_PASS" 'openid platform:admin')"
USER_TOKEN="$(get_token "$USER_CLIENT" "$USER_SECRET" "$TENANT_USER" "$TENANT_PASS" 'openid')"
[ -n "$ADMIN_TOKEN" ] && [ "$ADMIN_TOKEN" != null ] || { echo "failed to mint admin token" >&2; exit 4; }
[ -n "$USER_TOKEN" ]  && [ "$USER_TOKEN"  != null ] || { echo "failed to mint tenant token" >&2; exit 4; }

USER_SUB="$(jwt_claim "$USER_TOKEN" sub)"
USER_TENANT="$(jwt_claim "$USER_TOKEN" cf_tenant)"
ADMIN_SCOPE="$(jwt_claim "$ADMIN_TOKEN" scope)"
USER_AUD="$(jwt_claim "$USER_TOKEN" aud)"
echo "    admin  : cf_tenant=$(jwt_claim "$ADMIN_TOKEN" cf_tenant)  scope='$ADMIN_SCOPE'"
echo "    tenant : sub=$USER_SUB  cf_tenant=$USER_TENANT  aud='$USER_AUD'"

# Sanity: the realm mappers must have populated the claims we rely on.
[ "$USER_TENANT" = "$TENANT_A" ] && ok "tenant token carries cf_tenant=$TENANT_A (user-attribute mapper)" \
                                 || bad "tenant token cf_tenant='$USER_TENANT', expected $TENANT_A"
case " $ADMIN_SCOPE " in *" platform:admin "*) ok "admin token carries platform:admin scope";; *) bad "admin token missing platform:admin scope";; esac
case " $USER_AUD " in *cf-control*) ok "tenant token aud includes cf-control (audience mapper)";; *) bad "tenant token aud='$USER_AUD' missing cf-control";; esac

# ---------------------------------------------------------------------------
# Phase 1 — token verification.
# ---------------------------------------------------------------------------
hdr "Phase 1 — JWT verification"
c=$(req GET "$CONTROL_URL/v1/connectors");                 [ "$c" = 401 ] && ok "no token -> 401"       || bad "no token -> $c (want 401)"
c=$(req GET "$CONTROL_URL/v1/connectors" --tok "not.a.jwt"); [ "$c" = 401 ] && ok "garbage token -> 401" || bad "garbage token -> $c (want 401)"
c=$(req GET "$CONTROL_URL/v1/connectors" --tok "$USER_TOKEN"); [ "$c" = 200 ] && ok "valid tenant token -> 200" || bad "valid tenant token -> $c (want 200)"

# ---------------------------------------------------------------------------
# Phase 2 — tenant scoping + RBAC. The admin (platform:admin) provisions
# the two tenants; the tenant user then proves isolation + RBAC.
# ---------------------------------------------------------------------------
hdr "Phase 2 — tenant provisioning (platform admin)"
c=$(req POST "$CONTROL_URL/v1/tenants" --tok "$ADMIN_TOKEN" --json "{\"id\":\"$TENANT_A\",\"display_name\":\"Acme EU\"}")
case "$c" in 201|409) ok "admin create tenant $TENANT_A -> $c";; *) bad "admin create tenant $TENANT_A -> $c (want 201/409)";; esac
c=$(req POST "$CONTROL_URL/v1/tenants" --tok "$ADMIN_TOKEN" --json "{\"id\":\"$TENANT_B\",\"display_name\":\"Beta US\"}")
case "$c" in 201|409) ok "admin create tenant $TENANT_B -> $c";; *) bad "admin create tenant $TENANT_B -> $c (want 201/409)";; esac

hdr "Phase 2 — tenant isolation (tenant user)"
c=$(req GET "$CONTROL_URL/v1/connectors" --tok "$USER_TOKEN" --hdr "X-Tenant-Id: $TENANT_B")
[ "$c" = 403 ] && ok "read with X-Tenant-Id:$TENANT_B (foreign) -> 403" || bad "cross-tenant read -> $c (want 403)"

alias_a="e2e-$(date +%s)a"
alias_b="e2e-$(date +%s)b"
# Before any role binding the tenant user cannot write (RBAC deny).
c=$(req POST "$CONTROL_URL/v1/secrets/refs" --tok "$USER_TOKEN" \
      --json "{\"tenant_id\":\"$TENANT_A\",\"alias\":\"$alias_a\",\"uri\":\"vault://kv/$TENANT_A/e2e#password\"}")
[ "$c" = 403 ] && ok "secrets:write without a role binding -> 403 (RBAC deny)" || bad "unbound write -> $c (want 403)"

hdr "Phase 2 — RBAC grant + re-check"
c=$(req POST "$CONTROL_URL/v1/rbac/bindings" --tok "$ADMIN_TOKEN" \
      --json "{\"tenant_id\":\"$TENANT_A\",\"principal\":\"$USER_SUB\",\"role_id\":\"tenant-admin\"}")
case "$c" in 201|409) ok "admin bind $TENANT_USER -> tenant-admin in $TENANT_A -> $c";; *) bad "bind -> $c (want 201/409)";; esac

c=$(req POST "$CONTROL_URL/v1/secrets/refs" --tok "$USER_TOKEN" \
      --json "{\"tenant_id\":\"$TENANT_A\",\"alias\":\"$alias_a\",\"uri\":\"vault://kv/$TENANT_A/e2e#password\"}")
case "$c" in 201|409) ok "secrets:write into own tenant after binding -> $c (RBAC allow)";; *) bad "bound write own tenant -> $c (want 201/409)";; esac

c=$(req POST "$CONTROL_URL/v1/secrets/refs" --tok "$USER_TOKEN" \
      --json "{\"tenant_id\":\"$TENANT_B\",\"alias\":\"$alias_b\",\"uri\":\"vault://kv/$TENANT_B/e2e#password\"}")
[ "$c" = 403 ] && ok "secrets:write into foreign tenant $TENANT_B -> 403 (tenant match)" || bad "bound write foreign tenant -> $c (want 403)"

# ---------------------------------------------------------------------------
# Phase 4 — the /v1/auth/token broker really talks to Keycloak. A bogus
# authorization code must be rejected by the IdP and surfaced as 401.
# ---------------------------------------------------------------------------
hdr "Phase 4 — OIDC token-exchange broker"
broker=$(curl -s -w '\n%{http_code}' -X POST "$CONTROL_URL/v1/auth/token" \
  -H "Content-Type: application/json" \
  --data '{"grant_type":"authorization_code","code":"bogus-code","redirect_uri":"http://localhost:8091/auth/callback"}')
broker_code="$(printf '%s' "$broker" | tail -n1)"
broker_body="$(printf '%s' "$broker" | sed '$d')"
if [ "$broker_code" = 401 ]; then
  ok "broker exchanged a bogus code with Keycloak -> 401 ($(printf '%s' "$broker_body" | jq -r '.detail // .code // "rejected"' 2>/dev/null))"
elif [ "$broker_code" = 501 ]; then
  bad "broker returned 501 — control-plane is not configured with CF_CONTROL_KEYCLOAK_CLIENT_ID/_SECRET"
else
  bad "broker bogus-code exchange -> $broker_code (want 401)"
fi

# ---------------------------------------------------------------------------
# Summary.
# ---------------------------------------------------------------------------
hdr "Summary"
printf '  %d passed, %d failed\n' "$pass" "$fail"
[ "$fail" -eq 0 ] || exit 1
