# ADR-0006: Sigstore-based package signing

- **Status:** Accepted
- **Date:** 2025-01-15
- **Deciders:** Platform architecture, Security

## Context

Every connector wheel that the runtime loads is code executing inside a
trust boundary that touches customer data and third-party credentials.
The control plane must be able to prove, at load time, that a wheel
came from the expected publisher and has not been tampered with in
transit or at rest in the artifact index.

Traditional GPG signing works but is operationally painful (key
distribution, key rotation, revocation, developer UX). **Sigstore**
solves those with keyless signing tied to workload identity (OIDC via
the Fulcio CA) and a public transparency log (Rekor).

## Decision

- Every published connector wheel is signed with **`sigstore-python`**
  in the publishing pipeline, using the CI job's OIDC identity as the
  signing subject.
- The signature bundle (`.sigstore` file) is stored alongside the wheel
  in the private index and referenced from the control-plane catalog
  entry.
- On upload to the control plane, the API **verifies the signature
  against the expected OIDC issuer + subject** for the publisher; only
  packages that verify may transition from `draft` to `verified`.
- Runtime workers **re-verify the signature at wheel install time** and
  refuse to load a wheel whose signature does not match the catalog
  record.
- Key rotation is a non-event because signing keys are ephemeral. Trust
  is rotated by updating the accepted OIDC issuer/subject list in the
  control plane's policy.

## Consequences

- **Pro:** No long-lived private keys to protect, rotate, or revoke.
- **Pro:** Every signature is publicly transparency-logged in Rekor,
  giving auditable provenance for free.
- **Pro:** Ties artifact trust to CI identity, which is where the code
  actually got built — the strongest available link.
- **Con:** Requires the publishing pipeline to run in an OIDC-capable
  CI system (GitHub Actions, GitLab CI, Buildkite with OIDC, etc.).
  Acceptable — this is already a hard requirement for the pipeline.
- **Con:** Adds a Sigstore/Rekor dependency at publish and load time.
  Mitigation: signatures can be pre-verified and cached; offline
  verification against a pinned Rekor snapshot is supported by the
  `sigstore-python` client.
