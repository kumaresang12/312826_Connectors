"""Sigstore signature verification for uploaded wheels.

Design
------
Real Sigstore verification lives in the optional `[signing]` extra
(installs `sigstore-python`). The default install ships the two
non-networking verifiers below so tests and local dev stay hermetic:

- `AllowUnsignedVerifier` — accepts everything, records
  `verified=False` in the audit trail. Default in `permissive` mode.
- `RejectUnsignedVerifier` — refuses uploads that arrive without a
  bundle. Default in `strict` mode; the Sigstore verifier drops in on
  top of this when the extra is installed.

The endpoint calls `verify(wheel_bytes, bundle_bytes)` on the injected
verifier and stores the returned `SignatureVerdict` alongside the
version row so `/readyz` and audit consumers can see the state.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

SignatureMode = Literal["permissive", "strict", "verify"]


@dataclass(frozen=True, slots=True)
class SignatureVerdict:
    """Outcome of verifying (or not verifying) a signature bundle."""

    verified: bool
    verifier: str
    reason: str = ""


class SignatureRejected(ValueError):
    """Raised when a verifier decides an upload must not proceed."""


class SignatureVerifier(Protocol):
    mode: SignatureMode

    def verify(
        self, *, wheel: bytes, bundle: bytes | None
    ) -> SignatureVerdict: ...


class AllowUnsignedVerifier:
    """Permissive verifier used in tests and local dev.

    Records the presence-or-absence of a bundle but never rejects.
    """

    mode: SignatureMode = "permissive"

    def verify(
        self, *, wheel: bytes, bundle: bytes | None
    ) -> SignatureVerdict:
        del wheel  # unused; kept in signature for parity
        return SignatureVerdict(
            verified=False,
            verifier="allow-unsigned",
            reason=("no bundle provided" if bundle is None else "bundle recorded, not verified"),
        )


class RejectUnsignedVerifier:
    """Refuses uploads that lack a signature bundle.

    Used in `strict` mode when the `[signing]` extra is not installed —
    the platform still refuses unsigned artifacts even though it can't
    cryptographically verify the ones that are signed.
    """

    mode: SignatureMode = "strict"

    def verify(
        self, *, wheel: bytes, bundle: bytes | None
    ) -> SignatureVerdict:
        del wheel
        if bundle is None:
            raise SignatureRejected(
                "signature bundle is required in strict mode but none was provided"
            )
        return SignatureVerdict(
            verified=False,
            verifier="reject-unsigned",
            reason="bundle recorded; cryptographic verification requires the [signing] extra",
        )


def build_verifier(mode: SignatureMode) -> SignatureVerifier:
    """Return the default verifier for a given mode.

    In `verify` mode we optimistically try to import the real Sigstore
    verifier from the `[signing]` extra; if that import fails we fall
    back to `RejectUnsignedVerifier` so the platform still refuses
    unsigned artifacts.
    """

    if mode == "permissive":
        return AllowUnsignedVerifier()
    if mode == "strict":
        return RejectUnsignedVerifier()
    if mode == "verify":
        try:
            # Real verifier lives behind the `[signing]` extra; importing
            # lazily keeps the default install network-free.
            from control_plane_api.signing_sigstore import (  # noqa: PLC0415
                SigstoreVerifier,
            )
        except ImportError:
            return RejectUnsignedVerifier()
        return SigstoreVerifier()
    raise ValueError(f"unknown signature mode: {mode!r}")
