"""HMAC-SHA256 signing for outbound webhook deliveries.

Scheme (Stripe-style)
---------------------

Given a subscription's shared secret ``s`` (bytes), a wall-clock
timestamp ``t`` (integer seconds, UTC), and the exact request body
``b`` (bytes, as sent on the wire), the signature is::

    sig = HMAC-SHA256(s, f"{t}.".encode() + b).hexdigest()

Both ``t`` and ``sig`` are sent as headers:

- ``X-CF-Timestamp: {t}``
- ``X-CF-Signature: v1={sig}``

The ``v1=`` prefix leaves room to rotate to a stronger scheme without
breaking existing subscribers — verifiers must parse the prefix and
reject unknown ones.

Why sign over ``timestamp.body`` instead of just ``body``?
Because it lets subscribers reject **replays**: they check that
``now - t < skew_window`` before accepting. A stolen signed body
becomes worthless once the window closes.

Verification is deliberately in-tree (``verify_signature``) so
subscribers who want a reference implementation can vendor a single
file. It uses :func:`hmac.compare_digest` to avoid timing leaks.
"""

from __future__ import annotations

import hmac
from dataclasses import dataclass
from hashlib import sha256
from typing import Final

SIGNATURE_VERSION: Final[str] = "v1"
SIGNATURE_HEADER: Final[str] = "X-CF-Signature"
TIMESTAMP_HEADER: Final[str] = "X-CF-Timestamp"
EVENT_ID_HEADER: Final[str] = "X-CF-Event-Id"
DELIVERY_ID_HEADER: Final[str] = "X-CF-Delivery-Id"


@dataclass(frozen=True, slots=True)
class SignedHeaders:
    """The headers a delivery must carry to be verifiable."""

    signature: str
    timestamp: str
    event_id: str
    delivery_id: str

    def as_dict(self) -> dict[str, str]:
        return {
            SIGNATURE_HEADER: self.signature,
            TIMESTAMP_HEADER: self.timestamp,
            EVENT_ID_HEADER: self.event_id,
            DELIVERY_ID_HEADER: self.delivery_id,
        }


def _canonical_message(timestamp: int, body: bytes) -> bytes:
    """The exact byte-string signed. Kept private so callers can't drift."""
    return f"{timestamp}.".encode() + body


def sign(
    *,
    secret: bytes,
    body: bytes,
    timestamp: int,
    event_id: str,
    delivery_id: str,
) -> SignedHeaders:
    """Compute the ``X-CF-*`` headers for a delivery.

    ``body`` must be the exact bytes that will hit the wire — signing
    a pretty-printed variant of the JSON and sending the compact one
    is the classic HMAC footgun. The delivery worker enforces this by
    serialising once and reusing the buffer.
    """
    mac = hmac.new(secret, _canonical_message(timestamp, body), sha256)
    return SignedHeaders(
        signature=f"{SIGNATURE_VERSION}={mac.hexdigest()}",
        timestamp=str(timestamp),
        event_id=event_id,
        delivery_id=delivery_id,
    )


def verify_signature(
    *,
    secret: bytes,
    body: bytes,
    timestamp_header: str,
    signature_header: str,
    now: int,
    tolerance_seconds: int = 300,
) -> None:
    """Verify a delivery. Raises :class:`SignatureError` on any failure.

    Checks, in order:

    1. ``signature_header`` starts with ``v1=`` (unknown schemes are
       rejected rather than silently accepted).
    2. ``timestamp_header`` is a positive integer within
       ``tolerance_seconds`` of ``now``.
    3. The HMAC of ``timestamp.body`` under ``secret`` matches the
       header value, compared with :func:`hmac.compare_digest`.

    ``now`` is passed in (rather than read from the clock) so tests
    can pin time deterministically. The default tolerance of 5 min
    matches Stripe's; production subscribers can lower it if they
    have tight NTP.
    """
    if not signature_header.startswith(f"{SIGNATURE_VERSION}="):
        raise SignatureError(f"unknown signature scheme: {signature_header!r}")

    try:
        ts = int(timestamp_header)
    except ValueError as exc:
        raise SignatureError("timestamp is not an integer") from exc
    if ts <= 0:
        raise SignatureError("timestamp must be positive")
    if abs(now - ts) > tolerance_seconds:
        # Outside the skew window: reject as replay/stale.
        raise SignatureError(
            f"timestamp {ts} outside tolerance ({tolerance_seconds}s) of {now}"
        )

    provided = signature_header[len(SIGNATURE_VERSION) + 1 :]
    expected = hmac.new(secret, _canonical_message(ts, body), sha256).hexdigest()
    if not hmac.compare_digest(provided, expected):
        raise SignatureError("signature mismatch")


class SignatureError(Exception):
    """Raised by :func:`verify_signature` on any verification failure."""


__all__ = [
    "DELIVERY_ID_HEADER",
    "EVENT_ID_HEADER",
    "SIGNATURE_HEADER",
    "SIGNATURE_VERSION",
    "TIMESTAMP_HEADER",
    "SignatureError",
    "SignedHeaders",
    "sign",
    "verify_signature",
]
