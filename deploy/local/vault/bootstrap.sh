#!/bin/sh
#
# Start Vault against file storage and make it usable without a human.
#
# A non-dev Vault comes up sealed and, on a brand-new volume,
# uninitialised. Neither is something you want to hand-hold on every
# `docker compose up`, so this wrapper does four things:
#
#   1. initialises on first boot (one unseal key, threshold one) and
#      stashes the key + root token inside the data volume;
#   2. unseals on every boot using that stashed key;
#   3. enables kv-v2 at `secret/` — dev mode mounted it for free, file
#      storage does not;
#   4. mints a token with the fixed id every other service already
#      expects, so switching storage backends needs no other config
#      change anywhere in the stack.
#
# The stashed key makes this dev-only. See config.hcl.
set -eu

VAULT_ADDR="http://127.0.0.1:8200"
export VAULT_ADDR

DATA_DIR="/vault/file"
INIT_FILE="$DATA_DIR/.cf-init"
FIXED_TOKEN="${CF_VAULT_FIXED_TOKEN:-cf-dev-token}"

vault server -config=/vault/config/config.hcl &
server_pid=$!

# Wait for the API to answer at all. `vault status` exits 0 unsealed,
# 2 sealed (or uninitialised), and 1 when it cannot connect — so treat
# anything but 1 as "listening".
ready=0
i=0
while [ "$i" -lt 60 ]; do
  if vault status >/dev/null 2>&1; then
    ready=1
    break
  fi
  if [ "$?" != 1 ]; then
    ready=1
    break
  fi
  i=$((i + 1))
  sleep 1
done

if [ "$ready" != 1 ]; then
  echo "vault-bootstrap: API never came up" >&2
  kill "$server_pid" 2>/dev/null || true
  exit 1
fi

if [ ! -f "$INIT_FILE" ]; then
  echo "vault-bootstrap: fresh volume — initialising"
  raw="$(vault operator init -key-shares=1 -key-threshold=1)"
  unseal="$(printf '%s\n' "$raw" | sed -n 's/^Unseal Key 1: //p')"
  root="$(printf '%s\n' "$raw" | sed -n 's/^Initial Root Token: //p')"
  if [ -z "$unseal" ] || [ -z "$root" ]; then
    echo "vault-bootstrap: could not parse init output" >&2
    kill "$server_pid" 2>/dev/null || true
    exit 1
  fi
  printf 'CF_UNSEAL_KEY=%s\nCF_ROOT_TOKEN=%s\n' "$unseal" "$root" > "$INIT_FILE"
  chmod 600 "$INIT_FILE"
else
  echo "vault-bootstrap: existing volume — reusing stored keys"
fi

# shellcheck disable=SC1090
. "$INIT_FILE"

vault operator unseal "$CF_UNSEAL_KEY" >/dev/null
VAULT_TOKEN="$CF_ROOT_TOKEN"
export VAULT_TOKEN
echo "vault-bootstrap: unsealed"

if ! vault secrets list 2>/dev/null | grep -q '^secret/'; then
  vault secrets enable -path=secret -version=2 kv >/dev/null
  echo "vault-bootstrap: enabled kv-v2 at secret/"
fi

if ! vault token lookup "$FIXED_TOKEN" >/dev/null 2>&1; then
  vault token create -id="$FIXED_TOKEN" -policy=root -period=768h >/dev/null
  echo "vault-bootstrap: created fixed token"
fi

echo "vault-bootstrap: ready"
wait "$server_pid"
