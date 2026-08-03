# DevOps & Delivery Plan

> Companion to [`phased_implementation.md`](./phased_implementation.md),
> [`ci-publish.md`](../operations/ci-publish.md), and [`Web_page.md`](../web-console/Web_page.md).
>
> **Purpose.** Before the web console (or any external consumer) can
> call our APIs, the platform itself has to be built, published,
> deployed, versioned, observed, and rolled back. This plan captures
> the DevOps surface end-to-end: what already exists in the repo,
> what is missing, and the order in which to close the gaps.

The framework today produces two very different kinds of artifact:

1. **Framework code** — the workspace libraries (`libs/cf-*`) and
   services (`services/*`) we own and operate.
2. **Connector packages** — third-party or first-party wheels that
   ship on their own cadence and are uploaded to the control plane
   via the publish pipeline.

Both need a delivery story, and they are not the same story.

---

## 1. Current state (what already exists)

| Area | Status | Evidence |
|---|---|---|
| Connector publish pipeline (wheel → sign → register) | Done (Phase 1) | `.github/workflows/publish-connector.yml`, `tools/publish_connector.py`, [`ci-publish.md`](../operations/ci-publish.md) |
| Sigstore keyless signing for connectors | Done | `.github/workflows/publish-connector.yml`, ADR-0006 |
| Monorepo CI (lint + type + test) | Done | `.github/workflows/ci.yml` |
| Local dev harness (Postgres, Kafka, Vault, Jaeger) | Done | `deploy/local/docker-compose.yaml` |
| Prometheus recording rules | Partial | `deploy/prometheus/` |
| Grafana dashboards | Partial | `deploy/grafana/` |
| KEDA autoscaler (runtime-worker) | Skeleton | `deploy/keda/runtime-worker.scaledobject.yaml` |
| OPA / OpenFGA policy bundles | Partial | `deploy/policy/opa`, `deploy/policy/openfga` |
| **Service Dockerfiles** | **Missing** | none in repo (`grep Dockerfile` returns nothing) |
| **Image publish workflow (GHCR / ECR)** | **Missing** | no image build job in `.github/workflows/` |
| **Helm charts / Kustomize overlays** | **Missing** | no `deploy/helm` or `deploy/kustomize` tree |
| **Private PEP 503 index for connectors** | **Missing** | `ci-publish.md` calls this out as a follow-up |
| **Framework release / versioning policy** | **Missing** | no `RELEASING.md`, no changelog automation |
| **Environment topology (dev / stage / prod)** | **Missing** | no environment manifest, no promotion rules |
| **Secrets management runbook** | **Missing** | Vault is used at runtime but bootstrap isn't documented |
| **Backup / DR / restore drill** | **Missing** | no runbook under `docs/runbooks/` for the control-plane DB |
| **On-call / paging** | **Missing** | alerts exist in Prometheus rules but no routing tree |

The takeaway: **the connector-side pipeline is real; the
framework-side pipeline is not yet wired.** Everything below is
about closing that asymmetry.

---

## 2. Artifact taxonomy

Five artifact classes, five delivery paths. Confusing them is the
main way DevOps plans go wrong, so we name them explicitly.

| # | Artifact | Producer | Consumer | Distribution |
|---|---|---|---|---|
| A1 | **Library wheels** (`cf-core`, `cf-sdk`, `cf-auth`, …) | Monorepo release job | Connector authors, other services | Private PyPI index + PyPI mirror (public subset) |
| A2 | **Service container images** (`control-plane-api`, `runtime-worker`, `northbound-mcp`, …) | Monorepo release job | K8s clusters | GHCR (or ECR/Artifact Registry), tagged by git SHA + semver |
| A3 | **Connector wheels** (third-party or 1st-party like `salesforce-orders`) | Downstream repo or `connectors/` subtree | Control plane's `POST /v1/packages` | Signed wheel + `.sigstore` bundle, stored by `ArtifactStore` |
| A4 | **Deploy manifests** (Helm charts / Kustomize overlays) | Monorepo | Argo CD / Flux | OCI chart registry or Git-ops repo |
| A5 | **Policy bundles** (OPA rego, OpenFGA model) | Monorepo | Policy plane at runtime | OCI bundle or S3, hot-loaded |

Each row has a different signing story, a different SBOM story, and
a different rollback story — Sections 4–7 spell them out.

---

## 3. Environments and promotion

Three environments, one promotion direction:

```
     ┌──────────┐   auto on green main   ┌──────────┐   manual gate   ┌──────────┐
     │   dev    │ ─────────────────────▶ │  stage   │ ──────────────▶ │   prod   │
     └──────────┘                         └──────────┘                 └──────────┘
     ephemeral                            long-lived                   long-lived
     compose + kind                       real k8s, real vault         real k8s, real vault
     synthetic data                       masked prod snapshot          real tenants
```

Rules:

- **dev**: `docker compose` (existing `deploy/local/`) plus a `kind`
  cluster for anyone testing k8s-only surfaces (KEDA, OPA sidecar).
  Recycled per branch; no data retention.
- **stage**: mirror of prod topology, one replica per service, a
  weekly refresh of masked prod data. Every service image landing on
  `main` is deployed here automatically. Wave-graduation lives here
  first (see Phase 15 in the roadmap).
- **prod**: multi-AZ, HPA + KEDA scaled, real Vault, real Kafka,
  real Postgres with PITR. Promotion from stage is a manual GitHub
  Environment approval that references the stage soak duration and
  the wave-graduation SLO burn rate.

Environment config lives in `deploy/envs/<env>.yaml` (to be created)
and is consumed by Helm values / Kustomize overlays. No environment
name ever appears inside application code — only in the value files.

---

## 4. Framework release pipeline (missing today)

This is the biggest gap. Sketch of the target `release.yml`:

```
tag: v1.4.0
  │
  ├── build-libs      → uv build --wheel for every libs/cf-*/, upload to private index
  │                     (also mirror OSS subset to public PyPI)
  ├── build-images    → docker buildx bake for every services/*/, tag :sha and :v1.4.0
  ├── sign            → cosign sign --key … (or Sigstore keyless) for each image and wheel
  ├── sbom            → syft → SPDX JSON, attached as an OCI referrer + GH Release asset
  ├── attest          → cosign attest --type slsaprovenance for images
  ├── helm-package    → helm package deploy/helm/cf-platform, push to OCI chart registry
  └── release-notes   → git-cliff or towncrier from CHANGELOG fragments, opens PR to
                        bump the "current stable" pointer in deploy/envs/stage.yaml
```

Conventions:

- **Semver at the workspace level.** All `libs/cf-*` and
  `services/*` share the same version, cut from one tag. This is
  boring on purpose: matching versions across services makes support
  triage trivial ("what version are you on?" has one answer).
- **Connector wheels are versioned independently** — they already
  are, via the per-connector release workflow. Do not conflate them
  with framework releases.
- **Every image is signed and has an SBOM.** Non-negotiable; the
  control plane's own supply-chain story cannot be weaker than the
  one we impose on connectors (ADR-0006).
- **Release notes come from fragments**, not from hand-written
  markdown. Every PR that changes behaviour drops a file under
  `changes/` and the release job assembles them.

---

## 5. Container images (missing today)

Every service needs a Dockerfile with the same shape:

```dockerfile
# services/<name>/Dockerfile
FROM python:3.12-slim AS builder
RUN pip install --no-cache-dir uv==0.5.11
WORKDIR /src
COPY . /src
RUN uv sync --frozen --no-dev --package <service-name>

FROM python:3.12-slim
COPY --from=builder /src/.venv /app/.venv
COPY services/<name>/src /app/src
ENV PATH=/app/.venv/bin:$PATH PYTHONPATH=/app/src
USER 65532:65532
ENTRYPOINT ["python", "-m", "<service_module>"]
```

Non-negotiables:

- **Distroless-style base or `-slim` with a non-root UID.** Nothing
  runs as root, ever.
- **`uv sync --frozen`** to guarantee the deployed dependency set
  matches `uv.lock` byte-for-byte.
- **Two-stage build**, so the runtime image doesn't ship `uv`, `pip`,
  or the source tarball.
- **Health endpoints exposed on a well-known port** (`/healthz`,
  `/readyz`) matching the readiness probe in the Helm chart.
- **OTLP exporter configured via env** (`OTEL_EXPORTER_OTLP_ENDPOINT`)
  so the image is deployment-agnostic.

Services that need a Dockerfile in Phase D1 (see §10):

`control-plane-api`, `runtime-worker`, `scheduler`,
`northbound-rest`, `northbound-events`, `northbound-webhooks`,
`northbound-mcp`, `policy-plane`, `approvals`, `dlp`, `dlq-replay`,
`schema-registry-proxy`, `ingestion`.

---

## 6. Deploy manifests (missing today)

Pick one and commit — the framework should not accept both Helm and
Kustomize into the same repo, because operators will end up
maintaining two skews. Recommendation: **Helm chart per service,
plus one umbrella chart** (`deploy/helm/cf-platform`) that composes
them. Rationale:

- Helm's templating handles the KEDA + HPA + PDB + NetworkPolicy
  bundle that every service needs without a per-service copy.
- Chart versions are OCI artifacts, so they get the same signing and
  SBOM story as images.
- Argo CD's Helm support is first-class; the umbrella chart is
  literally the unit of promotion between environments.

Layout:

```
deploy/
  helm/
    cf-platform/                 # umbrella chart
      Chart.yaml
      values.yaml                # defaults
      templates/
    charts/
      control-plane-api/
      runtime-worker/
      northbound-mcp/
      ...
  envs/
    dev.yaml
    stage.yaml
    prod.yaml
```

Every chart must render (and be tested with `helm template`) with the
three `envs/*.yaml` files in CI, so an accidental value that only
resolves in prod fails on PR.

---

## 7. Private package index (missing today)

The connector pipeline pushes wheels to the control plane's
`ArtifactStore` — that is the source of truth for **runtime**
resolution — but developers, CI jobs, and connector authors also
need a **PEP 503 index** so they can `pip install cf-sdk` (or
`uv add cf-sdk`) against a private registry.

Options, in order of increasing operational cost:

1. **GitHub Packages (PyPI)** — free with the org, integrates with
   the same OIDC token the publish workflow already has. Downside:
   auth is per-user PAT for `pip`, which is awkward.
2. **AWS CodeArtifact / GCP Artifact Registry** — cloud-native,
   IAM-backed. Fits the "one identity plane" story.
3. **Self-hosted devpi** — most control, most ops burden.

Recommendation: **CodeArtifact (or the equivalent on your cloud) for
private libs, plus a mirror of the OSS subset (`cf-sdk`,
`cf-core`, `cf-proto`) to public PyPI** once the API is stable.
Publishing is a two-line addition to `release.yml`.

Connector wheels do **not** live in this index — they go to the
control plane. This split is deliberate: libraries are
build-time dependencies (resolved by uv), connectors are
runtime artifacts (resolved by the control plane's package
catalog).

---

## 8. Secrets, identity, and bootstrap

Runtime identity is Vault-backed today (`libs/cf-sdk/secrets.py`);
what is undocumented is **how Vault itself gets provisioned per
environment**. Fill that in:

- **Bootstrap runbook** at `docs/runbooks/vault-bootstrap.md`
  covering: KMS-backed auto-unseal, initial root token custody,
  transit engine for envelope encryption, PKI mount for internal
  mTLS, and the AppRole + Kubernetes-auth mounts each service uses.
- **CI OIDC → Vault** so GitHub Actions and Argo CD trade an OIDC
  token for a short-lived Vault token instead of a long-lived one.
- **No plaintext secrets in Helm values.** External Secrets Operator
  or Vault Secrets Operator projects them into k8s at runtime.
- **Rotation SLOs.** Encryption keys rotate quarterly, service
  credentials monthly, break-glass tokens on use. These belong in
  `docs/architecture/security-model.md` cross-referenced from here.

---

## 9. Observability, alerting, on-call

Prometheus rules and Grafana dashboards exist; what's missing is the
routing plane.

- **Alertmanager routes** at `deploy/alertmanager/` (to be created)
  mapping severity + service labels to a paging destination
  (PagerDuty / Opsgenie). Every rule in `deploy/prometheus/` must
  have a matching route or be labelled `severity: none`.
- **SLOs, not just alerts.** Each externally-facing service declares
  an SLO (availability + latency) in
  `deploy/prometheus/slo/<service>.yaml`; burn-rate alerts follow the
  Google multi-window multi-burn pattern (1h/5m fast, 6h/30m slow).
- **Runbook link on every alert.** `annotations.runbook_url` points
  at `docs/runbooks/<alert-name>.md`. An alert without a runbook is
  a bug.
- **Trace-sampling policy.** Head-based 10 %, tail-based 100 % for
  errors and > p95 latency. Configured at the collector, not per
  service.

---

## 10. Phased delivery

Landed as commits in the existing phase-per-commit convention. Phase
letters keep them distinct from the product roadmap in
`phased_implementation.md`.

### Phase D1 — Images and release skeleton (1 sprint)
Deliverables:
- A `Dockerfile` per service listed in §5.
- `.github/workflows/release.yml` doing build → sign → push to GHCR
  for a tag `v*`.
- `RELEASING.md` at the repo root spelling out the versioning
  policy from §4.
- One end-to-end release cut as `v0.1.0` proving the pipeline.

Exit criteria: `docker pull ghcr.io/<org>/cf-control-plane-api:v0.1.0`
works, image is signed, and `cosign verify` passes on a clean
machine.

### Phase D2 — Private index and library releases (1 sprint)
Deliverables:
- CodeArtifact repo (or chosen equivalent) provisioned via
  Terraform under `deploy/infra/`.
- `release.yml` extended with a `build-libs` job publishing every
  `libs/cf-*` wheel.
- `pyproject.toml` `[[tool.uv.index]]` entry pointing at the private
  index.
- OSS mirror job for the public subset, gated by a `pypi-release`
  label on the release PR.

Exit criteria: a fresh connector repo can `uv add cf-sdk` against
the private index with no local checkout.

### Phase D3 — Helm charts and environments (2 sprints)
Deliverables:
- `deploy/helm/charts/<service>/` for every service.
- `deploy/helm/cf-platform/` umbrella chart.
- `deploy/envs/{dev,stage,prod}.yaml`.
- `helm-lint` and `helm template` jobs in `ci.yml`.
- Argo CD `Application` manifests under `deploy/argocd/` pointing at
  the umbrella chart.

Exit criteria: `helm template deploy/helm/cf-platform -f deploy/envs/stage.yaml`
renders cleanly, and a stage cluster reconciles from Argo CD to a
green state.

### Phase D4 — Observability routing and SLOs (1 sprint)
Deliverables:
- Alertmanager config + routing tree.
- Per-service SLO files with burn-rate alerts.
- Runbook stubs under `docs/runbooks/` for every alert.
- Grafana dashboards provisioned via ConfigMap sidecar, not clicked
  in the UI.

Exit criteria: firing a synthetic alert in stage pages the on-call
rotation and lands in a runbook page within 60 s.

### Phase D5 — DR, backup, and gameday (1 sprint)
Deliverables:
- Postgres PITR configured; nightly logical backup to object storage.
- Vault snapshot cron.
- Kafka topic MirrorMaker to a DR region (or documented "we accept
  regional loss" ADR).
- `docs/gameday/restore-control-plane.md` runbook, exercised once in
  stage with timing recorded.

Exit criteria: a scripted "delete the control-plane DB" gameday in
stage restores to RPO ≤ 15 min and RTO ≤ 60 min.

### Phase D6 — Web console delivery (1 sprint, gated on Phase D3)
Deliverables:
- `services/console` (or `apps/console`) with its own Dockerfile and
  Helm chart following the same conventions.
- OIDC login wired to the same IdP the APIs trust.
- The MVP subset of pages from `Web_page.md` §MVP.

Exit criteria: an operator can log into the stage console and drive
the daily loop end-to-end.

---

## 11. Ownership and cadence

| Concern | Owner | Cadence |
|---|---|---|
| Framework release | Platform team | Two-week train, cut Thursdays |
| Connector release | Connector team | On demand (per-connector tag) |
| Helm chart bumps | Platform team | Per release train |
| Alertmanager routes | SRE | Reviewed monthly |
| Vault secret rotation | SRE + service owner | Per §8 SLOs |
| DR gameday | SRE | Quarterly |
| Dependency audit (`uv pip audit`, `trivy` on images) | Platform team | Weekly, blocking on `main` |

---

## 12. Cross-references

- Connector-side pipeline: [`ci-publish.md`](../operations/ci-publish.md)
- Product roadmap that this plan supports: [`phased_implementation.md`](./phased_implementation.md)
- Console pages that consume the deployed APIs: [`Web_page.md`](../web-console/Web_page.md)
- Signing policy: [`adr/0006-sigstore-signing.md`](../adr/0006-sigstore-signing.md)
- Wheel-only packaging policy: [`adr/0005-package-format-wheel.md`](../adr/0005-package-format-wheel.md)
- Auth broker (identities used by CI and services): [`adr/0007-auth-broker.md`](../adr/0007-auth-broker.md)

---

## 13. Open questions

1. **Cloud target.** AWS, GCP, or multi-cloud? Section 7 assumes
   CodeArtifact-shaped registries; a GCP-only shop swaps for
   Artifact Registry with no other changes.
2. **Argo CD vs Flux.** Both fit; the plan assumes Argo CD because
   its UI matches the "console-first" story from `Web_page.md`.
3. **Monorepo vs polyrepo for the console.** Same repo (`services/console`)
   is simpler; a separate repo keeps front-end tooling out of the
   Python monorepo's uv lockfile. Defer until Phase D6.
4. **Public OSS subset.** Which of `cf-sdk`, `cf-core`, `cf-proto` do
   we intend to ship to public PyPI? Answer drives §7 and the
   licensing footer of each package.

Answer these before Phase D1 kicks off; they change the shape of
the infra Terraform, not the shape of this plan.
