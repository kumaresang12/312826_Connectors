# 2. Temporal (durable orchestration)

Temporal is the durable backbone of the **ingestion lane**. The
`ingestion-worker` runs backfills as Temporal workflows so that a long sync
survives worker death and resumes from the last heartbeated page cursor, and so
that per-corpus **Schedules** keep ingestion refreshing itself.

Only the `ingestion-worker` talks to Temporal. The tool plane (scheduler →
Kafka → runtime-worker) does **not** use Temporal.

> Local wiring: the `temporal` service and the `ingestion-worker` env in
> [`deploy/local/docker-compose.yaml`](../../deploy/local/docker-compose.yaml)
> (both under the `temporal` compose profile). Client + workflow code:
> `services/ingestion/src/ingestion/temporal_worker.py`,
> `services/ingestion/src/ingestion/__main__.py`.

---

## 2.1 How the worker connects

- The worker connects with `Client.connect(TEMPORAL_TARGET, namespace=TEMPORAL_NAMESPACE)`
  using the pydantic data converter (so `IngestRequest`/`IngestResult` cross the
  workflow/activity boundary cleanly).
- It runs a worker on the fixed task queue **`cf-ingestion`**
  (`INGEST_TASK_QUEUE`).
- It reconciles one **Schedule per corpus** and self-heals orphaned runs against
  Temporal's terminal state.

### Environment variables

| Variable | Default | Local value | Meaning |
|----------|---------|-------------|---------|
| `TEMPORAL_TARGET` | `localhost:7233` | `temporal:7233` | Frontend gRPC endpoint (`host:port`). |
| `TEMPORAL_NAMESPACE` | `default` | `default` | Temporal namespace. |

Task queue (`cf-ingestion`) is a code constant, not an env var — a replacement
cluster does not need it pre-created; Temporal creates queues on first poll. You
**do** need the **namespace** to exist.

The local `temporal` service is a `temporalio/temporal:1.8.0` **dev server**
(`start-dev`, SQLite-backed, bundled Web UI on `:8233`). It's fine for a laptop;
production points the worker at a real cluster or Temporal Cloud.

---

## 2.2 Pointing at another Temporal — self-hosted cluster (plain gRPC)

If your target Temporal is reachable over plain (or network-level TLS-terminated)
gRPC and needs no client certificate or API key, this is pure configuration:

1. **Ensure the namespace exists** on the target (create it if not):

   ```bash
   temporal operator namespace create --address temporal.example.com:7233 cf-ingestion-prod
   ```

2. **Set the env** on `ingestion-worker` (compose override / k8s ConfigMap):

   ```bash
   TEMPORAL_TARGET=temporal.example.com:7233
   TEMPORAL_NAMESPACE=cf-ingestion-prod
   ```

3. **Drop the local dev server.** When self-hosting on Docker you no longer need
   the bundled `temporal` service — don't enable the `temporal` profile's dev
   server, just point `TEMPORAL_TARGET` at your cluster. In k8s, run Temporal via
   its Helm chart / operator (or Temporal Cloud) and omit any dev-server pod.

4. **Restart** the worker:

   ```bash
   docker compose up -d ingestion-worker
   ```

5. **Verify.** The worker logs, on connect:

   ```
   ingestion: worker connected to temporal.example.com:7233 (ns=cf-ingestion-prod) queue=cf-ingestion; registered corpora=N
   ```

   and workflows appear in your cluster's UI under the `cf-ingestion` task queue.

---

## 2.3 Pointing at Temporal Cloud / a mTLS or API-key cluster (needs a code change)

Temporal Cloud (and hardened self-hosted clusters) require **client mTLS
certificates** or an **API key**. The current `connect()` helper only passes
`target`, `namespace`, and the data converter — it does **not** wire TLS or
API-key auth — so this path needs a small, well-contained change to
`ingestion/temporal_worker.py`:

```295:304:services/ingestion/src/ingestion/temporal_worker.py
async def connect(target_host: str, *, namespace: str = "default") -> Client:
    """Connect a Temporal client with the pydantic data converter.

    The pydantic converter lets :class:`IngestRequest` / :class:`IngestResult`
    cross the workflow/activity boundary without bespoke (de)serialisation.
    """

    return await Client.connect(
        target_host, namespace=namespace, data_converter=pydantic_data_converter
    )
```

Extend it to pass the `temporalio` client's TLS / api-key options, driven by new
env vars, for example:

```python
from temporalio.client import Client, TLSConfig

async def connect(target_host: str, *, namespace: str = "default") -> Client:
    tls: TLSConfig | bool = False
    cert = os.environ.get("TEMPORAL_TLS_CERT")           # PEM path or bytes
    key = os.environ.get("TEMPORAL_TLS_KEY")
    if cert and key:
        tls = TLSConfig(
            client_cert=open(cert, "rb").read(),
            client_private_key=open(key, "rb").read(),
        )
    api_key = os.environ.get("TEMPORAL_API_KEY")
    return await Client.connect(
        target_host,
        namespace=namespace,
        data_converter=pydantic_data_converter,
        tls=tls if not api_key else True,
        api_key=api_key or None,
    )
```

Then configure (Temporal Cloud example):

```bash
TEMPORAL_TARGET=<your-namespace>.<acct>.tmprl.cloud:7233
TEMPORAL_NAMESPACE=<your-namespace>.<acct>
# either mTLS:
TEMPORAL_TLS_CERT=/etc/temporal/tls.crt
TEMPORAL_TLS_KEY=/etc/temporal/tls.key
# or API key auth:
TEMPORAL_API_KEY=<key>
```

Mount the certs (Docker volume / k8s Secret) and restart the worker.

> Keep the change confined to `connect()` — every call site
> (`_serve`, `_trigger`, schedule/reconcile loops) already routes through it, so
> one edit covers the whole worker.

---

## 2.4 Operational notes

- **Durability is Temporal's job.** Run reporting to the control plane
  (`/v1/runs`) is best-effort and never fatal to a backfill; the workflow id is
  the source of truth (`run_reporter.py`).
- **Schedules.** The worker reconciles a Temporal Schedule per corpus. If you
  move clusters, existing schedules do not migrate — the worker recreates them
  on the new cluster from the control-plane connection registry on boot.
- **Version skew.** Keep the `temporalio` client (in the `ingestion` service's
  `temporal` extra) compatible with your server version. The local dev server is
  `1.8.0`; a managed cluster/Cloud is typically newer and backward-compatible.
- **Kubernetes.** The `ingestion-worker` is a normal Deployment; it needs no
  host port. Give it the `TEMPORAL_*` env from a ConfigMap and any TLS material
  from a Secret. It also needs Vault access (`CF_INGEST_VAULT_*`) and the
  control-plane URL + PAT (`CF_INGEST_CONTROL_TOKEN`).

---

## 2.5 Verify checklist

- [ ] Target namespace exists.
- [ ] `TEMPORAL_TARGET` / `TEMPORAL_NAMESPACE` set on `ingestion-worker`.
- [ ] (Cloud/mTLS) `connect()` extended and TLS/API-key env + mounts in place.
- [ ] Worker log shows `connected to <target> (ns=…) queue=cf-ingestion`.
- [ ] A triggered backfill shows up in the target cluster's UI and resumes after
      a worker restart mid-run.
