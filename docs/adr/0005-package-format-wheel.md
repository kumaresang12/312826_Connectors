# ADR-0005: Package format is wheel + `connector.yaml`

- **Status:** Accepted
- **Date:** 2025-01-15
- **Deciders:** Platform architecture

## Context

A connector needs to travel from an author's laptop to a control-plane
catalog to a runtime worker pod, reproducibly and verifiably. The
industry has three plausible envelopes:

1. **OCI image** — universal but heavy; couples the connector to a
   base image and a container runtime; slow to hot-load.
2. **Language-native archive (wheel / jar / npm)** — light, cache-
   friendly, hot-loadable via entry points; single-language.
3. **Custom archive format** — maximum control, maximum invention.

Because ADR-0001 makes the stack Python-only, option 2 becomes the
natural choice, and Python already has a mature distribution format
(the wheel) with signing tooling and PEP 517 build backends.

## Decision

A connector is distributed as a **PEP 427 wheel** with:

- A standard `pyproject.toml` declaring an entry point in the
  `connector_framework.plugins` group that resolves to the
  `ConnectorPlugin` subclass.
- A **`connector.yaml`** file bundled at the wheel root, containing the
  static manifest (a serialised `ConnectorPackage` from `cf-core`).
  This is what the control plane validates on upload; the plugin's
  `spec()` method must return an equivalent object at runtime.
- A **`SOURCES.txt`** / build-info stamp for provenance.
- A Sigstore signature bundle (see ADR-0006) attached at publish time.

The runtime worker loads connector wheels via `importlib.metadata`
entry points; no service restart is required to add a connector to a
warm-pooled worker whose base image already includes the wheel, and
image rebuilds cover the cold path.

We deliberately **do not** ship connectors as OCI images in v1. If a
connector genuinely needs a non-Python native binary, it declares that
binary as a wheel-level extra and the worker image includes it — but
the connector artifact itself remains a wheel.

## Consequences

- **Pro:** Small (kilobytes to a few MB), cache-friendly, cryptographically
  signable, and hot-loadable.
- **Pro:** Reuses the entire Python packaging ecosystem (PyPI-style
  private indexes, `pip`/`uv`, dependency resolution, extras).
- **Con:** No OS-level isolation between connectors in one worker.
  Mitigation: run one connector per worker deployment for tenant-
  sensitive or resource-hungry connectors; use Kubernetes-level limits
  for the rest.
- **Con:** Wheels are architecture-specific when they include C
  extensions. Mitigation: build `manylinux` + `musllinux` wheels in CI
  for the connector's declared platforms.
