#!/usr/bin/env bash
#
# One-command Kubernetes install of the entire connector-framework stack.
#
#   ./deploy/k8s/up.sh                 # create the cluster and install everything
#   ./deploy/k8s/up.sh --fresh         # delete the cluster first (clean slate)
#   ./deploy/k8s/up.sh --skip-build    # reuse images already loaded in the node
#   ./deploy/k8s/up.sh --skip-cognee   # leave the memory sink out (faster build)
#
# It creates a dedicated `cf-local` kind cluster, builds the images, loads them
# into the node, and applies every manifest into ONE namespace
# (connector-framework): Postgres, Kafka, Vault, Keycloak, Temporal, Cognee,
# Prometheus/Alertmanager/Jaeger, all sixteen application services, and the
# package seeder.
#
# WHY IMAGE BUILDS ARE FAST HERE. deploy/local/services.Dockerfile installs the
# WHOLE uv workspace, and its only per-service inputs are SERVICE/MODULE/PORT
# build args that end up in the CMD. So one image serves all sixteen Python
# services and each Deployment simply overrides `args`. Compose builds it ~23
# times and leans on the layer cache; here it is built once and loaded once,
# which is the difference between a one-click install and a coffee break.
#
# Tear down with ./deploy/k8s/down.sh (see --help there for the levels).
set -euo pipefail

CLUSTER="cf-local"
NAMESPACE="connector-framework"

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd "$here/../.." && pwd)"
local_dir="$root/deploy/local"

fresh=0
skip_build=0
skip_cognee=0
for arg in "$@"; do
  case "$arg" in
    --fresh) fresh=1 ;;
    --skip-build) skip_build=1 ;;
    --skip-cognee) skip_cognee=1 ;;
    -h | --help) sed -n '2,26p' "${BASH_SOURCE[0]}" | sed 's/^#\s\?//'; exit 0 ;;
    *) echo "unknown arg: $arg" >&2; exit 2 ;;
  esac
done

# Every kubectl call is pinned to this cluster's context. The alternative —
# `kubectl config use-context` — would silently repoint whatever cluster the
# operator was already working in, and this repo's own docs assume a
# `kind-substrate` cluster may exist alongside.
kctl() { kubectl --context "kind-${CLUSTER}" "$@"; }

# ---------------------------------------------------------------------------
# Preflight
# ---------------------------------------------------------------------------
for tool in docker kind kubectl; do
  command -v "$tool" >/dev/null 2>&1 || {
    echo "ERROR: '$tool' is not installed or not on PATH" >&2
    exit 1
  }
done
docker info >/dev/null 2>&1 || {
  echo "ERROR: the Docker daemon is not reachable — start Docker and retry" >&2
  exit 1
}

# The cluster publishes the SAME host ports the compose stack does, because the
# console bundle and every Keycloak token hard-code them. That makes the two
# stacks mutually exclusive, and the failure mode if we did not check is an
# opaque "port is already allocated" from kind halfway through.
busy=""
for port in 8080 8091 8380 5432 9092; do
  if /usr/bin/env python3 - "$port" <<'PY' 2>/dev/null
import socket, sys
s = socket.socket()
s.settimeout(0.4)
try:
    s.connect(("127.0.0.1", int(sys.argv[1])))
except OSError:
    sys.exit(1)
sys.exit(0)
PY
  then busy="$busy $port"; fi
done
if [[ -n "$busy" ]] && ! kind get clusters 2>/dev/null | grep -qx "$CLUSTER"; then
  echo "ERROR: host port(s)$busy are already in use." >&2
  echo "       The compose stack uses the same ports. Stop it first:" >&2
  echo "         ./deploy/local/down.sh" >&2
  exit 1
fi

# ---------------------------------------------------------------------------
# Cluster
# ---------------------------------------------------------------------------
if [[ "$fresh" == "1" ]]; then
  echo ">> deleting existing '$CLUSTER' cluster (--fresh)"
  kind delete cluster --name "$CLUSTER" >/dev/null 2>&1 || true
fi

if kind get clusters 2>/dev/null | grep -qx "$CLUSTER"; then
  echo ">> reusing existing kind cluster '$CLUSTER'"
else
  echo ">> creating kind cluster '$CLUSTER' (host ports match the compose stack)"
  kind create cluster --config "$here/kind-cluster.yaml"
fi

# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------
if [[ "$skip_build" == "1" ]]; then
  echo ">> skipping image build (--skip-build)"
else
  echo ">> building the shared service image (one build for all 16 services)"
  docker build -t cf/services:dev \
    -f "$local_dir/services.Dockerfile" "$root"

  echo ">> building the web console (VITE_API_BASE_URL is baked in at build time)"
  docker build -t cf/web-console:dev \
    --build-arg VITE_API_BASE_URL="http://localhost:8080" \
    "$root/web-console"

  echo ">> building the demo Postgres (debezium + wal2json, for postgres-cdc)"
  docker build -t cf/demo-postgres:dev "$local_dir/fixtures/postgres-cdc"

  if [[ "$skip_cognee" == "0" ]]; then
    echo ">> building Cognee (the published image lacks the cognee[aws] extra)"
    docker build -t cf-local/cognee-bedrock:main \
      -f "$local_dir/memory/cognee.Dockerfile" "$local_dir/memory"
  fi
fi

echo ">> loading images into the kind node"
images=(cf/services:dev cf/web-console:dev cf/demo-postgres:dev)
[[ "$skip_cognee" == "0" ]] && images+=(cf-local/cognee-bedrock:main)
for image in "${images[@]}"; do
  echo "   $image"
  kind load docker-image "$image" --name "$CLUSTER"
done

# ---------------------------------------------------------------------------
# Config that lives in files
# ---------------------------------------------------------------------------
# Generated from the compose-era files rather than duplicated into YAML, so the
# realm, the Vault bootstrap and the Prometheus rules have exactly one source
# of truth across both deployment shapes.
echo ">> creating namespace and config"
kctl apply -f "$here/manifests/00-namespace.yaml"

cm_from_file() {
  local name="$1"; shift
  kctl create configmap "$name" -n "$NAMESPACE" "$@" \
    --dry-run=client -o yaml | kctl apply -f - >/dev/null
  echo "   configmap/$name"
}

cm_from_file keycloak-realm --from-file="realm-cf.json=$local_dir/keycloak/realm-cf.json"
cm_from_file vault-config --from-file="config.hcl=$local_dir/vault/config.hcl"
cm_from_file vault-bootstrap --from-file="bootstrap.sh=$local_dir/vault/bootstrap.sh"
cm_from_file demo-postgres-seed --from-file="10-seed.sql=$local_dir/fixtures/postgres-cdc/seed.sql"
cm_from_file prometheus-config --from-file="$root/deploy/prometheus"

# Bedrock credentials for Cognee's graph building, from the environment or the
# same deploy/local/.env compose reads. Absent is fine: documents still land and
# stay searchable by content, only the knowledge graph is skipped.
if [[ -f "$local_dir/.env" ]]; then
  # shellcheck disable=SC1091
  set -a; source "$local_dir/.env"; set +a
fi
kctl create secret generic cognee-bedrock -n "$NAMESPACE" \
  --from-literal=LLM_API_KEY="${BEDROCK_API_KEY:-}" \
  --from-literal=AWS_ACCESS_KEY_ID="${AWS_ACCESS_KEY_ID:-}" \
  --from-literal=AWS_SECRET_ACCESS_KEY="${AWS_SECRET_ACCESS_KEY:-}" \
  --from-literal=AWS_SESSION_TOKEN="${AWS_SESSION_TOKEN:-}" \
  --from-literal=AWS_REGION="${AWS_REGION:-us-east-1}" \
  --from-literal=AWS_REGION_NAME="${AWS_REGION:-us-east-1}" \
  --from-literal=AWS_DEFAULT_REGION="${AWS_REGION:-us-east-1}" \
  --dry-run=client -o yaml | kctl apply -f - >/dev/null
echo "   secret/cognee-bedrock"

# ---------------------------------------------------------------------------
# Workloads
# ---------------------------------------------------------------------------
# A completed Job's pod template is immutable, so re-running this script would
# fail to re-apply the seeder. Deleting it first makes `up.sh` re-runnable and
# re-publishes the catalogue, which is idempotent anyway.
kctl delete job package-seeder -n "$NAMESPACE" --ignore-not-found >/dev/null

echo ">> applying manifests"
if [[ "$skip_cognee" == "1" ]]; then
  # Everything except Cognee itself. The two ingestion services write *through*
  # it, so without it they would sit in their wait loop forever — scale them to
  # zero rather than leave pods pending. The rest of the stack is unaffected:
  # ingestion is the only consumer of the memory sink.
  for manifest in "$here"/manifests/*.yaml; do
    [[ "$(basename "$manifest")" == "25-cognee.yaml" ]] && continue
    kctl apply -f "$manifest" >/dev/null
  done
  kctl scale deployment ingestion-worker ingestion-webhook-sink \
    -n "$NAMESPACE" --replicas=0 >/dev/null
  echo "   (--skip-cognee: ingestion-worker + ingestion-webhook-sink scaled to 0)"
else
  kctl apply -f "$here/manifests/"
fi

echo ">> waiting for every deployment to become available (first boot pulls"
echo "   images and initialises Postgres/Keycloak/Cognee — allow ~10 min)"
kctl wait --for=condition=Available deployment --all -n "$NAMESPACE" --timeout=20m

echo ">> waiting for the package seeder to publish the connector catalogue"
kctl wait --for=condition=Complete job/package-seeder -n "$NAMESPACE" --timeout=5m ||
  echo ">> WARN: package-seeder did not complete; check 'kubectl logs job/package-seeder'"

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
# Reuses the compose-era script unchanged — it talks to Vault over HTTP and
# takes the address from the environment, and the cluster answers on the same
# host port. Idempotent; skips itself if the secrets file is absent.
echo ">> seeding dev Vault with connector credentials"
VAULT_ADDR="http://localhost:8200" VAULT_TOKEN="cf-dev-token" \
  "$local_dir/fixtures/seed-vault.sh" || echo ">> WARN: vault seed failed (continuing)"

cat <<EOF

>> stack is up in namespace '$NAMESPACE' on cluster '$CLUSTER':
     console     http://localhost:8091
     control API http://localhost:8080/docs
     keycloak    http://localhost:8380        (admin/admin)
     temporal    http://localhost:8233        (Web UI)
     cognee      http://localhost:8000/docs   (memory sink)
     prometheus  http://localhost:9090
     jaeger      http://localhost:16686

   The control plane trusts the X-CF-Principal header in this stack, so the
   fixture scripts and curl recipes in docs/ work as written. Keycloak is
   running for the OIDC flow, but services are not verifying JWTs — see
   deploy/k8s/README.md for why, and how to turn it on.

   Connections are NOT seeded: they live in the database, and this cluster
   starts with an empty one. Create them in the console, or run a fixture:
     CONTROL_PLANE_URL=http://localhost:8080 \\
       deploy/local/fixtures/servicenow/register.sh

   kubectl --context kind-$CLUSTER -n $NAMESPACE get pods
   ./deploy/k8s/down.sh --help

EOF

kctl get pods -n "$NAMESPACE"
