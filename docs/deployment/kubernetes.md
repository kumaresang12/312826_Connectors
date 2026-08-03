# 3. Kubernetes

> **Status.** Two things ship, for two different audiences.
>
> 1. **A working local install** at [`deploy/k8s/`](../../deploy/k8s/README.md):
>    `./deploy/k8s/up.sh` creates a `kind` cluster and brings the whole stack up
>    in one namespace — 28 Deployments plus the package seeder, on the same host
>    ports as compose. It is a **development harness**, not a production posture:
>    single-replica infra, a self-unsealing Vault, and header-trust auth.
> 2. **The KEDA autoscaler** at
>    [`deploy/keda/runtime-worker.scaledobject.yaml`](../../deploy/keda/runtime-worker.scaledobject.yaml),
>    which targets the same `runtime-worker` Deployment the harness installs.
>
> There is still **no** Helm chart. The manifests in the sections below are a
> **reference blueprint** for a real cluster — bring-your-own managed Postgres,
> Kafka, Vault and Temporal, migrations as Jobs, Ingress and TLS — which you can
> adapt into your own kustomize base/overlays or chart. They mirror the local
> compose topology exactly, so anything that runs under `docker.md` maps 1:1.
>
> Where the two disagree, the harness documents why in
> [`deploy/k8s/README.md`](../../deploy/k8s/README.md); the notable case is
> migrations, which it runs as initContainers rather than the Jobs described in
> §3.4 so that the installer stays re-runnable.

## 3.1 Topology & principles

- **App services are stateless.** All durable state lives in Postgres, Kafka,
  Vault, and Temporal. So every app service is a plain `Deployment`; scale
  horizontally at will.
- **Migrations are one-shot `Job`s** that must complete before the owning
  Deployment starts (mirrors the `*-migrate` containers in compose).
- **The `runtime-worker` is the autoscaling hot path** — KEDA scales it on Kafka
  consumer lag. Everything else scales on CPU/RPS via a normal HPA if needed.
- **Bring your own infra.** Run Postgres, Kafka, Vault, and Temporal as managed
  services or via their operators; do **not** use the dev-mode single-node
  versions from the local stack in production.

Suggested namespace: `connector-framework` (the shipped KEDA object already uses
it).

```bash
kubectl create namespace connector-framework
```

## 3.2 Infrastructure dependencies

| Dependency | Recommended | Consumed via |
|------------|-------------|--------------|
| PostgreSQL | Managed (RDS/Cloud SQL) or an operator (CNPG/Zalando) | `CF_*_DATABASE_URL` (asyncpg DSN) |
| Kafka | MSK / Confluent / Strimzi operator, SASL+TLS | `CF_*_KAFKA_BOOTSTRAP_SERVERS` |
| Vault | HashiCorp Vault (HA) + an auth method | `CF_*_VAULT_ADDR`, token/role |
| Temporal | Temporal Cloud or the Temporal Helm chart | `TEMPORAL_*` on `ingestion-worker` |
| Enterprise Memory | Cognee (or your backend) | `CF_INGEST_MEMORY_BACKEND` + `CF_INGEST_COGNEE_*` |
| Prometheus | kube-prometheus-stack | KEDA trigger + dashboards |

Which services need what (from the compose `depends_on`):

| Needs… | Services |
|--------|----------|
| Postgres | control-plane-api, northbound-rest, northbound-webhooks, approvals, dlq-replay, southbound-events, retry-orchestrator, runtime-worker (health) |
| Kafka | control-plane-api, northbound-rest, northbound-events, northbound-webhooks, dlq-replay, scheduler, runtime-worker, retry-orchestrator |
| Vault | control-plane-api, runtime-worker, ingestion-worker, ingestion-webhook-sink |
| Temporal | ingestion-worker |

## 3.3 Config and secrets

Put non-secret config in a `ConfigMap` and secrets in a `Secret` (ideally
projected from Vault via the Vault Agent Injector or External Secrets Operator).

```yaml
# configmap.yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: cf-config
  namespace: connector-framework
data:
  CF_CONTROL_AUTH_MODE: "keycloak"
  CF_CONTROL_KEYCLOAK_ISSUER: "https://id.example.com/realms/cf"
  CF_CONTROL_KEYCLOAK_JWKS_URI: "https://id.example.com/realms/cf/protocol/openid-connect/certs"
  CF_CONTROL_KEYCLOAK_AUDIENCE: "cf-control"
  CF_CONTROL_KEYCLOAK_TENANT_CLAIM: "cf_tenant"
  CF_CONTROL_KAFKA_BOOTSTRAP_SERVERS: "kafka-bootstrap:9092"
  CF_CONTROL_VAULT_ADDR: "https://vault.example.com"
  CF_CONTROL_VAULT_KV_MOUNT: "secret"
  OTEL_EXPORTER_OTLP_ENDPOINT: "http://otel-collector.observability:4318"
---
# secret.yaml (prefer External Secrets / Vault injector over a literal Secret)
apiVersion: v1
kind: Secret
metadata:
  name: cf-secrets
  namespace: connector-framework
type: Opaque
stringData:
  CF_CONTROL_DATABASE_URL: "postgresql+asyncpg://cf:REDACTED@pg:5432/cf"
  CF_CONTROL_KEYCLOAK_CLIENT_SECRET: "REDACTED"
  CF_CONTROL_VAULT_TOKEN: "REDACTED"     # or use a Vault auth role instead
```

## 3.4 Database migrations as Jobs

Run one Job per database-owning service *before* the Deployment. Gate the
Deployment with an init container or an Argo/Helm hook; the simplest portable
option is a Helm `post-install`/`pre-upgrade` hook or an Argo CD sync-wave.

```yaml
# job-control-plane-migrate.yaml
apiVersion: batch/v1
kind: Job
metadata:
  name: control-plane-migrate
  namespace: connector-framework
spec:
  backoffLimit: 3
  template:
    spec:
      restartPolicy: Never
      containers:
        - name: migrate
          image: registry.example.com/cf/control-plane-api:1.2.3
          command: ["/workspace/.venv/bin/alembic", "upgrade", "head"]
          workingDir: /workspace/services/control-plane-api
          envFrom:
            - configMapRef: { name: cf-config }
            - secretRef: { name: cf-secrets }
```

Repeat for `northbound-rest`, `northbound-webhooks`, `approvals`, `dlq-replay`,
`southbound-events`, `retry-orchestrator` (each with its own `working_dir` and
`CF_*_DATABASE_URL`). Migrations are idempotent.

## 3.5 An app Deployment + Service (control-plane-api)

```yaml
# deploy-control-plane-api.yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: control-plane-api
  namespace: connector-framework
  labels: { app.kubernetes.io/name: control-plane-api }
spec:
  replicas: 2
  selector: { matchLabels: { app.kubernetes.io/name: control-plane-api } }
  template:
    metadata:
      labels: { app.kubernetes.io/name: control-plane-api }
    spec:
      containers:
        - name: control-plane-api
          image: registry.example.com/cf/control-plane-api:1.2.3
          command: ["/workspace/.venv/bin/python", "-m", "control_plane_api"]
          ports: [{ containerPort: 8080 }]
          envFrom:
            - configMapRef: { name: cf-config }
            - secretRef: { name: cf-secrets }
          readinessProbe:
            httpGet: { path: /readyz, port: 8080 }
            initialDelaySeconds: 10
            periodSeconds: 10
          livenessProbe:
            httpGet: { path: /healthz, port: 8080 }
            periodSeconds: 15
          resources:
            requests: { cpu: 100m, memory: 256Mi }
            limits:   { cpu: "1",  memory: 512Mi }
---
apiVersion: v1
kind: Service
metadata:
  name: control-plane-api
  namespace: connector-framework
spec:
  selector: { app.kubernetes.io/name: control-plane-api }
  ports: [{ port: 8080, targetPort: 8080 }]
```

Clone this per HTTP service, changing `name`, `image` build (SERVICE/MODULE),
`-m <module>`, and `containerPort` per the port table in
[local-development.md](./local-development.md#application-services). Every ASGI
service exposes `/healthz` (most also `/readyz`) and supports a `--check` flag
that builds its wiring and exits 0 — handy for a startup probe.

## 3.6 The runtime-worker (no Service, autoscaled)

The worker is a background Kafka consumer — no HTTP, no Service. Deploy it, then
let KEDA drive replicas.

```yaml
# deploy-runtime-worker.yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: runtime-worker          # MUST match the KEDA ScaledObject target
  namespace: connector-framework
spec:
  replicas: 1                   # KEDA overrides this
  selector: { matchLabels: { app.kubernetes.io/name: runtime-worker } }
  template:
    metadata:
      labels: { app.kubernetes.io/name: runtime-worker }
    spec:
      containers:
        - name: runtime-worker
          image: registry.example.com/cf/runtime-worker:1.2.3
          command: ["/workspace/.venv/bin/python", "-m", "runtime_worker"]
          envFrom:
            - configMapRef: { name: cf-config }
            - secretRef: { name: cf-secrets }
          env:
            - name: CF_WORKER_KAFKA_CONNECTORS
              value: "aws-s3,servicenow,github"   # the plugins this pool hosts
```

### KEDA autoscaler (shipped)

Apply the shipped ScaledObject (adjust `serverAddress`/threshold via an overlay):

```bash
kubectl apply -f deploy/keda/runtime-worker.scaledobject.yaml
```

It scales the `runtime-worker` Deployment on the summed Kafka consumer-lag
metric `cf_kafka_consumer_lag{service="runtime-worker"}`:

| Setting | Value |
|---------|-------|
| Trigger | Prometheus query on consumer lag |
| Threshold | **500** messages per replica |
| `minReplicaCount` / `maxReplicaCount` | **1** / **50** |
| `pollingInterval` / `cooldownPeriod` | 15s / 300s |
| Scale-up | up to +100% every 30s (bursty lag) |
| Scale-down | −25% every 60s after 300s stable |

Requires the KEDA operator installed and a Prometheus reachable at the
configured `serverAddress` (default `http://prometheus.observability.svc:9090`).

## 3.7 Ingress / TLS

Expose the public surfaces behind an Ingress (or Gateway API) with TLS:

```yaml
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: cf-ingress
  namespace: connector-framework
  annotations: { cert-manager.io/cluster-issuer: letsencrypt }
spec:
  tls: [{ hosts: [api.example.com, app.example.com], secretName: cf-tls }]
  rules:
    - host: api.example.com     # control-plane-api
      http: { paths: [{ path: /, pathType: Prefix, backend: { service: { name: control-plane-api, port: { number: 8080 } } } }] }
    - host: app.example.com     # web-console
      http: { paths: [{ path: /, pathType: Prefix, backend: { service: { name: web-console, port: { number: 8091 } } } }] }
```

Rebuild `web-console` with `VITE_API_BASE_URL=https://api.example.com` and the
OIDC `VITE_OIDC_*` build args pointing at your Keycloak, because Vite bakes them
into the client bundle at build time.

## 3.8 Recommended rollout order

1. Namespace, `ConfigMap`, `Secret` (or External Secrets), Vault auth.
2. Infra ready (Postgres, Kafka, Vault, Temporal, Prometheus, Keycloak).
3. Migration `Job`s → wait for completion.
4. `control-plane-api`, then the other northbound/satellite Deployments + Services.
5. `runtime-worker` Deployment + KEDA ScaledObject; `ingestion-worker` (Temporal).
6. Ingress + TLS; rebuild/point the console.
7. **Bootstrap data** — the same steps as every other path:
   [create tenants/users/PATs](./users-and-auth.md), then
   [create connections](./connections.md), against the control-plane API URL.

> There is no "seed" job for tenants/connections in Kubernetes — they are created
> through the API exactly as documented in the next two pages. The
> `package-seeder` only publishes connector *packages* and ensures a `dev`
> tenant.
