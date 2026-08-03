#!/usr/bin/env bash
#
# Tear the Kubernetes stack down. Three levels, mirroring the compose ones:
#
#   ./deploy/k8s/down.sh              # stop everything, KEEP data (compose `down`)
#   ./deploy/k8s/down.sh --volumes    # also wipe the volumes (compose `down -v`)
#   ./deploy/k8s/down.sh --cluster    # delete the whole kind cluster
#
# The default removes every Deployment and Job, so nothing is running and no
# host port is held — but it leaves the PersistentVolumeClaims alone, so your
# control-plane database, Vault secrets, Keycloak realm edits and Cognee graph
# are all still there when you run up.sh again.
#
# --volumes is the destructive one: Postgres loses tenants, connections and run
# history; Vault loses every credential (re-run fixtures/seed-vault.sh and
# re-enter anything created in the console wizard); Keycloak re-imports the `cf`
# realm from realm-cf.json on the next boot.
#
# --cluster is the full reset. It also frees the host ports for the compose
# stack, and is the fastest way back to a known-good state.
set -euo pipefail

CLUSTER="cf-local"
NAMESPACE="connector-framework"

mode="stop"
for arg in "$@"; do
  case "$arg" in
    -v | --volumes) mode="volumes" ;;
    --cluster) mode="cluster" ;;
    -h | --help) sed -n '2,20p' "${BASH_SOURCE[0]}" | sed 's/^#\s\?//'; exit 0 ;;
    *) echo "unknown arg: $arg" >&2; exit 2 ;;
  esac
done

kctl() { kubectl --context "kind-${CLUSTER}" "$@"; }

if ! kind get clusters 2>/dev/null | grep -qx "$CLUSTER"; then
  echo ">> kind cluster '$CLUSTER' does not exist — nothing to do"
  exit 0
fi

if [[ "$mode" == "cluster" ]]; then
  echo ">> deleting kind cluster '$CLUSTER' (everything, including volumes)"
  kind delete cluster --name "$CLUSTER"
  echo ">> done. Host ports are free for the compose stack again."
  exit 0
fi

echo ">> stopping all workloads in namespace '$NAMESPACE'"
kctl delete deployment,job --all -n "$NAMESPACE" --ignore-not-found

if [[ "$mode" == "volumes" ]]; then
  echo ">> deleting persistent volume claims (control-plane DB, Vault, Keycloak, Cognee)"
  # After the workloads, never before: a PVC with a running consumer stays
  # Terminating until the pod releases it.
  kctl delete pvc --all -n "$NAMESPACE" --ignore-not-found
  echo ">> data wiped. The next up.sh starts from an empty database."
else
  echo ">> data kept. Volumes still hold the control-plane DB, Vault secrets,"
  echo "   Keycloak realm edits and the Cognee graph."
fi

echo
echo ">> the cluster itself is still running (kind cluster '$CLUSTER'), which"
echo "   means its host ports are still bound. Free them with:"
echo "     ./deploy/k8s/down.sh --cluster"
