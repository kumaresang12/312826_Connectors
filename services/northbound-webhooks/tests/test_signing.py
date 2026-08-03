"""HMAC signing + verification tests."""

from __future__ import annotations

import hmac
from hashlib import sha256

import pytest
from northbound_webhooks import (
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    SignatureError,
    sign,
    verify_signature,
)


class TestSign:
    def test_produces_v1_prefixed_hex_signature(self) -> None:
        headers = sign(
            secret=b"topsecret",
            body=b'{"hello":"world"}',
            timestamp=1_700_000_000,
            event_id="evt-1",
            delivery_id="dlv-1",
        )
        assert headers.signature.startswith("v1=")
        # 64 hex chars for SHA-256.
        assert len(headers.signature) == len("v1=") + 64

    def test_signature_covers_timestamp_and_body(self) -> None:
        """Same body but different timestamps yields different signatures."""
        h1 = sign(
            secret=b"k",
            body=b"same",
            timestamp=1,
            event_id="e",
            delivery_id="d",
        )
        h2 = sign(
            secret=b"k",
            body=b"same",
            timestamp=2,
            event_id="e",
            delivery_id="d",
        )
        assert h1.signature != h2.signature

    def test_as_dict_includes_all_headers(self) -> None:
        headers = sign(
            secret=b"k",
            body=b"",
            timestamp=1,
            event_id="evt",
            delivery_id="dlv",
        )
        d = headers.as_dict()
        assert d[SIGNATURE_HEADER] == headers.signature
        assert d[TIMESTAMP_HEADER] == "1"
        assert d["X-CF-Event-Id"] == "evt"
        assert d["X-CF-Delivery-Id"] == "dlv"


class TestVerify:
    def test_round_trip(self) -> None:
        body = b'{"payload":true}'
        headers = sign(
            secret=b"k",
            body=body,
            timestamp=1_000,
            event_id="e",
            delivery_id="d",
        )
        # Same clock, no drift — must succeed.
        verify_signature(
            secret=b"k",
            body=body,
            timestamp_header=headers.timestamp,
            signature_header=headers.signature,
            now=1_000,
            tolerance_seconds=60,
        )

    def test_rejects_unknown_scheme(self) -> None:
        with pytest.raises(SignatureError, match="unknown signature scheme"):
            verify_signature(
                secret=b"k",
                body=b"",
                timestamp_header="1",
                signature_header="v99=deadbeef",
                now=1,
                tolerance_seconds=60,
            )

    def test_rejects_body_tampering(self) -> None:
        body = b"original"
        headers = sign(
            secret=b"k",
            body=body,
            timestamp=1,
            event_id="e",
            delivery_id="d",
        )
        with pytest.raises(SignatureError, match="signature mismatch"):
            verify_signature(
                secret=b"k",
                body=b"tampered",
                timestamp_header=headers.timestamp,
                signature_header=headers.signature,
                now=1,
                tolerance_seconds=60,
            )

    def test_rejects_wrong_secret(self) -> None:
        body = b"x"
        headers = sign(
            secret=b"right",
            body=body,
            timestamp=1,
            event_id="e",
            delivery_id="d",
        )
        with pytest.raises(SignatureError, match="signature mismatch"):
            verify_signature(
                secret=b"wrong",
                body=body,
                timestamp_header=headers.timestamp,
                signature_header=headers.signature,
                now=1,
                tolerance_seconds=60,
            )

    def test_rejects_stale_timestamp(self) -> None:
        headers = sign(
            secret=b"k",
            body=b"",
            timestamp=1_000,
            event_id="e",
            delivery_id="d",
        )
        # ``now`` is well outside the 60s tolerance.
        with pytest.raises(SignatureError, match="outside tolerance"):
            verify_signature(
                secret=b"k",
                body=b"",
                timestamp_header=headers.timestamp,
                signature_header=headers.signature,
                now=10_000,
                tolerance_seconds=60,
            )

    def test_rejects_non_integer_timestamp(self) -> None:
        with pytest.raises(SignatureError, match="not an integer"):
            verify_signature(
                secret=b"k",
                body=b"",
                timestamp_header="not-a-number",
                signature_header="v1=" + "0" * 64,
                now=1,
                tolerance_seconds=60,
            )

    def test_rejects_non_positive_timestamp(self) -> None:
        with pytest.raises(SignatureError, match="must be positive"):
            verify_signature(
                secret=b"k",
                body=b"",
                timestamp_header="0",
                signature_header="v1=" + "0" * 64,
                now=1,
                tolerance_seconds=60,
            )

    def test_matches_stripe_style_reference(self) -> None:
        """Independent check: sign() should equal a bare HMAC over 't.body'."""
        secret = b"my-secret"
        body = b'{"x":1}'
        timestamp = 1_234_567_890
        expected_mac = hmac.new(
            secret, f"{timestamp}.".encode() + body, sha256
        ).hexdigest()
        headers = sign(
            secret=secret,
            body=body,
            timestamp=timestamp,
            event_id="e",
            delivery_id="d",
        )
        assert headers.signature == f"v1={expected_mac}"
