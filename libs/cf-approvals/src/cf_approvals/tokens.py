"""Signed single-use approval token codec.

Wire form is ``<b64u(payload_json)>.<key_id>.<b64u(hmac_sha256)>`` --
three dot-separated base64url segments, no padding. Choosing HMAC over
JWT keeps the dependency surface minimal (stdlib only) and lets us
commit to a single canonical serialisation (Pydantic ``model_dump_json``
with ``sort_keys``-equivalent field ordering).

Key management
--------------

:class:`ApprovalTokenSigner` accepts a mapping of ``key_id -> secret``
so an operator can rotate keys without a downtime window: new tokens
are minted under the current ``active_key_id``; the verifier accepts
any known key, so in-flight tokens from the old key still verify until
they expire.

Nonce handling
--------------

The signer generates a 128-bit random nonce (`secrets.token_urlsafe(16)`)
and embeds it in the claim set. The runtime worker records
``(request_id, nonce)`` in a bounded LRU when it consumes the token and
rejects any subsequent presentation as :class:`ReplayedApprovalTokenError`.
The store lives in the worker because only the worker can atomically
consume it against the run state.
"""

from __future__ import annotations

import base64
import hmac
import json
import secrets
from datetime import UTC, datetime
from hashlib import sha256
from typing import Final, Mapping

from cf_approvals.errors import (
    ExpiredApprovalTokenError,
    InvalidApprovalTokenError,
)
from cf_approvals.models import ApprovalToken

# ``.`` is the separator; the payload segment MUST NOT contain it (b64url
# does not emit ``.``) so a naive split is unambiguous.
_SEP: Final[str] = "."


# ---------------------------------------------------------------------------
# base64url helpers -- stdlib does not expose an un-padded variant.
# ---------------------------------------------------------------------------


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64u_decode(text: str) -> bytes:
    # Re-pad to a multiple of 4 before decoding; the token wire form
    # strips padding to stay URL-safe.
    padding = "=" * (-len(text) % 4)
    try:
        return base64.urlsafe_b64decode(text + padding)
    except (ValueError, base64.binascii.Error) as exc:  # type: ignore[attr-defined]
        raise InvalidApprovalTokenError("token segment is not valid base64url") from exc


# ---------------------------------------------------------------------------
# Signer
# ---------------------------------------------------------------------------


class ApprovalTokenSigner:
    """Mints signed :class:`ApprovalToken` wire strings.

    ``keys`` maps opaque key ids to raw secret bytes (>= 32 bytes
    recommended). Callers rotate by adding a new entry, flipping
    ``active_key_id``, and eventually dropping the old entry once no
    live token could still be minted under it (i.e. after
    ``max_token_ttl``).
    """

    __slots__ = ("_active_key_id", "_keys")

    def __init__(
        self,
        *,
        keys: Mapping[str, bytes],
        active_key_id: str,
    ) -> None:
        if not keys:
            raise ValueError("at least one signing key is required")
        if active_key_id not in keys:
            raise ValueError(
                f"active_key_id={active_key_id!r} is not in the provided keys"
            )
        for kid, secret in keys.items():
            if not isinstance(secret, (bytes, bytearray)):
                raise TypeError(f"key {kid!r}: secret must be bytes")
            if len(secret) < 16:
                raise ValueError(f"key {kid!r}: secret must be >= 16 bytes")
        self._keys: dict[str, bytes] = dict(keys)
        self._active_key_id = active_key_id

    @property
    def active_key_id(self) -> str:
        return self._active_key_id

    def known_key_ids(self) -> tuple[str, ...]:
        return tuple(self._keys)

    def mint(self, token: ApprovalToken) -> str:
        """Return the wire form of ``token`` signed by the active key."""
        payload_bytes = _canonical_payload(token)
        key = self._keys[self._active_key_id]
        sig = hmac.new(key, payload_bytes, sha256).digest()
        return _SEP.join(
            (
                _b64u_encode(payload_bytes),
                self._active_key_id,
                _b64u_encode(sig),
            )
        )


# ---------------------------------------------------------------------------
# Verifier
# ---------------------------------------------------------------------------


class ApprovalTokenVerifier:
    """Verifies wire-form tokens produced by :class:`ApprovalTokenSigner`.

    Accepts any key id known at construction time; the caller decides
    when to retire a key by removing it from the mapping. The verifier
    does **not** consult a nonce store -- replay protection is enforced
    by the runtime worker, which owns the run state.
    """

    __slots__ = ("_keys",)

    def __init__(self, *, keys: Mapping[str, bytes]) -> None:
        if not keys:
            raise ValueError("at least one verification key is required")
        self._keys: dict[str, bytes] = dict(keys)

    def verify(self, wire: str, *, now: datetime | None = None) -> ApprovalToken:
        """Return the :class:`ApprovalToken` iff ``wire`` verifies and is unexpired.

        Raises :class:`InvalidApprovalTokenError` for any signature,
        format, or unknown-key failure; :class:`ExpiredApprovalTokenError`
        when the token verified but ``expires_at`` is in the past.
        """
        if not isinstance(wire, str) or wire.count(_SEP) != 2:
            raise InvalidApprovalTokenError("token must be three '.'-separated segments")
        payload_seg, kid, sig_seg = wire.split(_SEP)
        key = self._keys.get(kid)
        if key is None:
            raise InvalidApprovalTokenError(f"unknown signing key id: {kid!r}")

        payload_bytes = _b64u_decode(payload_seg)
        provided_sig = _b64u_decode(sig_seg)
        expected_sig = hmac.new(key, payload_bytes, sha256).digest()
        if not hmac.compare_digest(expected_sig, provided_sig):
            raise InvalidApprovalTokenError("signature mismatch")

        try:
            claims = json.loads(payload_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise InvalidApprovalTokenError("payload is not valid JSON") from exc

        try:
            token = ApprovalToken.model_validate(claims)
        except Exception as exc:  # pydantic ValidationError -- keep import light
            raise InvalidApprovalTokenError(
                f"payload does not match ApprovalToken schema: {exc}"
            ) from exc

        current = now if now is not None else datetime.now(UTC)
        if token.expires_at <= current:
            raise ExpiredApprovalTokenError(
                f"token expired at {token.expires_at.isoformat()}"
            )
        return token


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _canonical_payload(token: ApprovalToken) -> bytes:
    """Serialise the token to canonical JSON bytes.

    Uses ``model_dump(mode='json')`` (so datetimes become ISO strings)
    and then ``json.dumps`` with sorted keys and no whitespace. Anything
    else would let a producer smuggle a different byte sequence past
    the signer.
    """
    data = token.model_dump(mode="json")
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")


def generate_nonce() -> str:
    """Return a fresh URL-safe 128-bit nonce.

    Exposed so callers who mint their own :class:`ApprovalToken`
    instances (tests, the approvals service) use the same width as the
    runtime worker's replay guard expects.
    """
    return secrets.token_urlsafe(16)


def hash_payload(canonical_bytes: bytes) -> str:
    """Return the hex sha256 of a canonicalised run payload.

    The service calls this on the pending request; the worker calls it
    again on the resumed request and refuses execution on mismatch --
    that closes the "approve one payload, execute a different one"
    hole.
    """
    return sha256(canonical_bytes).hexdigest()


__all__ = [
    "ApprovalTokenSigner",
    "ApprovalTokenVerifier",
    "generate_nonce",
    "hash_payload",
]
