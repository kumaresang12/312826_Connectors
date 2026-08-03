"""Unit tests for :mod:`cf_approvals.tokens` -- the signed token codec.

Covers:

* Signer/verifier round-trip through the wire form.
* Signature tampering (payload, sig, key id) all raise
  :class:`InvalidApprovalTokenError` with a distinct reason code.
* Expired tokens raise :class:`ExpiredApprovalTokenError`, not
  :class:`InvalidApprovalTokenError`.
* Key rotation: verifier accepts any known key id; unknown ids are
  rejected.
* ``generate_nonce()`` returns URL-safe, high-entropy strings.
* ``hash_payload()`` is stable / deterministic.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from cf_approvals import (
    ApprovalToken,
    ApprovalTokenSigner,
    ApprovalTokenVerifier,
    ExpiredApprovalTokenError,
    InvalidApprovalTokenError,
    generate_nonce,
    hash_payload,
)

KEY_A = b"a" * 32
KEY_B = b"b" * 32


def _sample_token(*, exp_delta: timedelta = timedelta(minutes=5)) -> ApprovalToken:
    now = datetime.now(UTC)
    return ApprovalToken(
        request_id="req-1",
        tenant="acme",
        run_id="run-1",
        connector="salesforce",
        capability="salesforce.orders.write",
        gate="jit",
        approver_subject="alice@acme",
        payload_digest="deadbeef" * 8,
        nonce=generate_nonce(),
        issued_at=now,
        expires_at=now + exp_delta,
    )


class TestRoundTrip:
    def test_signer_and_verifier_round_trip(self) -> None:
        signer = ApprovalTokenSigner(keys={"k1": KEY_A}, active_key_id="k1")
        verifier = ApprovalTokenVerifier(keys={"k1": KEY_A})
        token = _sample_token()

        wire = signer.mint(token)
        restored = verifier.verify(wire)

        assert restored == token

    def test_wire_form_is_three_dot_segments(self) -> None:
        signer = ApprovalTokenSigner(keys={"k1": KEY_A}, active_key_id="k1")
        wire = signer.mint(_sample_token())
        assert wire.count(".") == 2


class TestTampering:
    def test_payload_tamper_is_invalid(self) -> None:
        signer = ApprovalTokenSigner(keys={"k1": KEY_A}, active_key_id="k1")
        verifier = ApprovalTokenVerifier(keys={"k1": KEY_A})
        wire = signer.mint(_sample_token())
        payload_seg, kid, sig = wire.split(".")
        # Flip one byte -- still valid b64u, but content differs.
        tampered = payload_seg[:-1] + ("A" if payload_seg[-1] != "A" else "B")
        with pytest.raises(InvalidApprovalTokenError) as exc_info:
            verifier.verify(f"{tampered}.{kid}.{sig}")
        assert exc_info.value.reason_code == "invalid_approval_token"

    def test_signature_tamper_is_invalid(self) -> None:
        signer = ApprovalTokenSigner(keys={"k1": KEY_A}, active_key_id="k1")
        verifier = ApprovalTokenVerifier(keys={"k1": KEY_A})
        wire = signer.mint(_sample_token())
        payload, kid, sig = wire.split(".")
        # Flip the FIRST base64 char of the signature -- that char
        # holds a full 6 bits of the first sig byte, so any change is
        # guaranteed to decode to a different byte sequence (unlike
        # the trailing char, which only carries 4 bits of the last
        # byte and can round-trip through several encodings).
        first = sig[0]
        replacement = "A" if first != "A" else "B"
        tampered = replacement + sig[1:]
        with pytest.raises(InvalidApprovalTokenError):
            verifier.verify(f"{payload}.{kid}.{tampered}")

    def test_unknown_key_id_is_invalid(self) -> None:
        signer = ApprovalTokenSigner(keys={"k1": KEY_A}, active_key_id="k1")
        verifier = ApprovalTokenVerifier(keys={"other": KEY_B})
        wire = signer.mint(_sample_token())
        with pytest.raises(InvalidApprovalTokenError) as exc_info:
            verifier.verify(wire)
        assert "unknown signing key id" in exc_info.value.message

    def test_wrong_segment_count_is_invalid(self) -> None:
        verifier = ApprovalTokenVerifier(keys={"k1": KEY_A})
        with pytest.raises(InvalidApprovalTokenError):
            verifier.verify("only.two")
        with pytest.raises(InvalidApprovalTokenError):
            verifier.verify("a.b.c.d")

    def test_non_base64url_segment_is_invalid(self) -> None:
        verifier = ApprovalTokenVerifier(keys={"k1": KEY_A})
        with pytest.raises(InvalidApprovalTokenError):
            verifier.verify("!!!.k1.???")


class TestExpiry:
    def test_expired_token_raises_expired_not_invalid(self) -> None:
        signer = ApprovalTokenSigner(keys={"k1": KEY_A}, active_key_id="k1")
        verifier = ApprovalTokenVerifier(keys={"k1": KEY_A})
        token = _sample_token(exp_delta=timedelta(seconds=-1))
        wire = signer.mint(token)
        with pytest.raises(ExpiredApprovalTokenError) as exc_info:
            verifier.verify(wire)
        assert exc_info.value.reason_code == "approval_token_expired"

    def test_verify_uses_provided_now(self) -> None:
        signer = ApprovalTokenSigner(keys={"k1": KEY_A}, active_key_id="k1")
        verifier = ApprovalTokenVerifier(keys={"k1": KEY_A})
        token = _sample_token(exp_delta=timedelta(minutes=5))
        wire = signer.mint(token)
        # Simulate a clock 10 minutes into the future.
        future = datetime.now(UTC) + timedelta(minutes=10)
        with pytest.raises(ExpiredApprovalTokenError):
            verifier.verify(wire, now=future)


class TestKeyRotation:
    def test_verifier_accepts_any_known_kid(self) -> None:
        # Old key still valid; new key is active.
        signer_old = ApprovalTokenSigner(keys={"old": KEY_A}, active_key_id="old")
        signer_new = ApprovalTokenSigner(keys={"new": KEY_B}, active_key_id="new")
        verifier = ApprovalTokenVerifier(keys={"old": KEY_A, "new": KEY_B})

        wire_old = signer_old.mint(_sample_token())
        wire_new = signer_new.mint(_sample_token())

        assert verifier.verify(wire_old).request_id == "req-1"
        assert verifier.verify(wire_new).request_id == "req-1"

    def test_signer_rejects_active_kid_not_in_keys(self) -> None:
        with pytest.raises(ValueError):
            ApprovalTokenSigner(keys={"k1": KEY_A}, active_key_id="k2")

    def test_signer_rejects_short_key(self) -> None:
        with pytest.raises(ValueError):
            ApprovalTokenSigner(keys={"k1": b"short"}, active_key_id="k1")

    def test_signer_rejects_non_bytes_key(self) -> None:
        with pytest.raises(TypeError):
            ApprovalTokenSigner(keys={"k1": "notbytes"}, active_key_id="k1")  # type: ignore[dict-item]


class TestNonceAndHash:
    def test_generate_nonce_is_url_safe_and_high_entropy(self) -> None:
        seen: set[str] = set()
        for _ in range(200):
            n = generate_nonce()
            assert len(n) >= 16
            # Must not contain characters that would collide with the
            # token separator or need percent-encoding in URLs.
            assert "." not in n
            assert "/" not in n
            assert "+" not in n
            seen.add(n)
        assert len(seen) == 200  # no collisions across 200 draws

    def test_hash_payload_is_deterministic_hex_sha256(self) -> None:
        assert hash_payload(b"") == (
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        )
        assert hash_payload(b"abc") == (
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        )