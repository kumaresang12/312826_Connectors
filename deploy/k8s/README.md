# Kubernetes harness (one-command local install)

Runs the **entire** connector framework on a local Kubernetes cluster in one
command, in a single namespace, with the same host ports the compose stack uses.

```bash
./deploy/k8s/up.sh          # create the cluster + install everything
./deploy/k8s/down.sh        # stop everything, keep the data
./deploy/k8s/down.sh --cluster   # delete the cluster entirely
```

Then open the console at <http://localhost:8091>.

Requires `docker`, [`kind`](https://kind.sigs.k8s.io/), and `kubectl`. Nothing
else — no Helm, no kustomize, no cluster of your own.

> **The compose stack and this stack cannot run at the same time.** Both publish
> ports 8080/8091/8380/5432/9092 on the host, because the console bundle and
> every Keycloak token hard-code them. `up.sh` checks and tells you to run
> `./deploy/local/down.sh` first.

## What you get

One namespace, `connector-framework`, containing 28 Deployments and one Job:

| Group | Workloads |
| --- | --- |
| Data | `postgres`, `demo-postgres`, `kafka`, `zookeeper` |
| Platform | `vault`, `keycloak`, `temporal`, `cognee` |
| Observability | `prometheus`, `alertmanager`, `jaeger` |
| Control plane | `control-plane-api`, `web-console` |
| Northbound | `northbound-rest`, `northbound-events`, `northbound-webhooks`, `northbound-mcp` |
| Satellites | `scheduler`, `approvals`, `policy-plane`, `dlp`, `dlq-replay`, `southbound-events`, `schema-registry-proxy` |
| Workers | `runtime-worker`, `retry-orchestrator`, `ingestion-worker`, `ingestion-webhook-sink` |
| Bootstrap | `package-seeder` (Job) |

Host URLs, identical to compose:

| URL | Service |
| --- | --- |
| <http://localhost:8091> | Web console |
| <http://localhost:8080/docs> | Control-plane API |
| <http://localhost:8380> | Keycloak (`admin`/`admin`) |
| <http://localhost:8233> | Temporal Web UI |
| <http://localhost:8000/docs> | Cognee |
| <http://localhost:9090> | Prometheus |
| <http://localhost:16686> | Jaeger |

## How it works, and why

**One image for sixteen services.** `deploy/local/services.Dockerfile` installs
the whole uv workspace; its only per-service inputs are `SERVICE`/`MODULE`/`PORT`
build args that land in the `CMD`. So `up.sh` builds it **once** and each
Deployment overrides `args` with its own module and port. Compose builds the same
image ~23 times and leans on the layer cache; building and loading it once is
what makes the install a single click rather than a coffee break.

**`args`, never `command`.** In Kubernetes `command` replaces the ENTRYPOINT,
which here is `tini`. Losing `tini` loses signal forwarding, and a Kafka consumer
that never sees SIGTERM leaves its group by timeout instead of leaving cleanly.
Overriding `args` is what compose's `command:` actually does.

**Migrations are initContainers, not Jobs.**
[`docs/deployment/kubernetes.md`](../../docs/deployment/kubernetes.md) §3.4
describes them as Jobs, which is right for a release pipeline. This is a
*re-runnable installer*, and a Job's pod template is immutable — a second
`up.sh` could not re-apply seven of them, so the script would need
delete-then-wait orchestration for each. An initContainer is idempotent by
construction (`alembic upgrade head` on a migrated database is a no-op) and puts
the ordering in the object instead of the shell. The app container still never
migrates itself, which is the property that mattered.

**NodePorts, pinned.** `kind-cluster.yaml` forwards each compose host port to a
NodePort, and every Service hard-codes its `nodePort` to match. NodePorts are
legal only in 30000-32767, so they cannot equal the host port: the rule is
`30000 +` the last three digits (8080 → 30080), moving to the `31000` band where
that collides (9090 → 31090, since 30090 belongs to the scheduler on 8090). This
whole apparatus exists because the console is a Vite SPA whose API base URL is
baked in at build time, and because Keycloak pins every token's `iss` to
`http://localhost:8380`. Change a port on one side only and the stack stops being
coherent — which is why the test asserts reachability from the compose port
rather than the naming rule.

**Config comes from the compose-era files.** The Keycloak realm, the Vault
bootstrap script and config, the CDC seed SQL and the whole Prometheus directory
are turned into ConfigMaps by `up.sh` with `--from-file`. They are not copied
into YAML, so there is exactly one source of truth for both deployment shapes —
including the Prometheus scrape targets, which are bare names like
`control-plane-api:8080` and resolve to these Services unchanged.

## Deliberate differences from `deploy/local/up.sh`

**Auth is header-trust, not Keycloak mode.** `up.sh` under compose layers
`keycloak/docker-compose.keycloak.yaml`, which makes every service verify JWTs.
That works there because the platform-admin PAT the machine callers present
already exists in the compose Postgres volume. This cluster starts with an
**empty** database, so that PAT does not exist yet — a Keycloak-mode control
plane would reject the `package-seeder` and you would get a stack with an empty
catalogue. Keycloak still runs, with the `cf` realm imported, so the OIDC flow
and `deploy/local/keycloak/e2e.sh` are available; the services just are not
verifying tokens. Mint a PAT and set `CONTROL_TOKEN` in the `cf-secrets` Secret
to move to Keycloak mode.

**Connections are not seeded.** Packages are (all 34, via `package-seeder`), but
connections live in the database and this one starts empty. The MCP tool list
and `southbound-events` name connections like `acme-servicenow-dev` that will not
exist until you create them — in the console, or with a fixture:

```bash
CONTROL_PLANE_URL=http://localhost:8080 \
  INSTANCE_URL=https://devNNNNN.service-now.com CLIENT_ID=... CLIENT_SECRET=... \
  CREATE_INSTANCE=1 deploy/local/fixtures/servicenow/register.sh
```

**`demo-generator` is omitted.** It is behind the compose `demo` profile and
`up.sh` never enables it. Add a Deployment running the same `psql` insert loop
if you want the steady CDC event stream.

**Temporal is not persisted.** `server start-dev` keeps its history in an
embedded database on no volume, matching compose. A lost workflow history is
acceptable locally; production points the ingestion worker at a real cluster.

## Teardown levels

| Command | Effect |
| --- | --- |
| `down.sh` | Deletes every Deployment and Job. Nothing runs; **data survives** in the PVCs (compose `down`). |
| `down.sh --volumes` | Also deletes the PVCs: Postgres, Vault, Keycloak and Cognee all wiped (compose `down -v`). |
| `down.sh --cluster` | Deletes the kind cluster. Also frees the host ports for the compose stack. |

After `--volumes`, re-run `deploy/local/fixtures/seed-vault.sh` and re-enter any
credentials created in the console wizard — they are written straight to Vault by
the control plane and are not mirrored anywhere.

## Autoscaling

`deploy/keda/runtime-worker.scaledobject.yaml` targets a Deployment named
`runtime-worker` in `connector-framework`, which is exactly what this installs.
Install KEDA and apply it, and the worker scales on Kafka consumer lag:

```bash
kubectl --context kind-cf-local apply -f deploy/keda/runtime-worker.scaledobject.yaml
```

The worker's `CF_WORKER_NODE_ID` comes from `metadata.name` rather than the fixed
`worker-local` compose uses, so scaled replicas report distinct node ids instead
of appearing as a single worker.

## Troubleshooting

```bash
alias k='kubectl --context kind-cf-local -n connector-framework'

k get pods                       # what is not Running
k describe pod <pod>             # why it is not scheduled or not ready
k logs <pod> -c migrate          # a stuck initContainer
k logs job/package-seeder        # an empty connector catalogue
k rollout restart deploy/<name>  # pick up a rebuilt image
```

A pod stuck in `Init:0/1` is almost always waiting on a dependency by design —
the wait loops log `waiting for <host>:<port>` every two seconds, so `k logs
<pod> -c wait-for-deps` tells you which one.

After changing service code, rebuild and reload before restarting:

```bash
docker build -t cf/services:dev -f deploy/local/services.Dockerfile .
kind load docker-image cf/services:dev --name cf-local
k rollout restart deploy/control-plane-api
```
