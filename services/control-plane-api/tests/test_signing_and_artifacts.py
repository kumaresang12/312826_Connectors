"""Unit tests for signature verifiers and artifact storage."""

from __future__ import annotations

from pathlib import Path

import pytest
from control_plane_api.artifacts import LocalArtifactStore
from control_plane_api.signing import (
    AllowUnsignedVerifier,
    RejectUnsignedVerifier,
    SignatureRejected,
    build_verifier,
)

# ---------------------------------------------------------------------------
# Verifiers
# ---------------------------------------------------------------------------


class TestSignatureVerifiers:
    def test_allow_unsigned_without_bundle(self) -> None:
        v = AllowUnsignedVerifier().verify(wheel=b"", bundle=None)
        assert v.verified is False
        assert v.verifier == "allow-unsigned"
        assert "no bundle" in v.reason

    def test_allow_unsigned_with_bundle(self) -> None:
        v = AllowUnsignedVerifier().verify(wheel=b"", bundle=b"bundle")
        assert v.verified is False
        assert "recorded" in v.reason

    def test_reject_unsigned_raises_without_bundle(self) -> None:
        with pytest.raises(SignatureRejected):
            RejectUnsignedVerifier().verify(wheel=b"", bundle=None)

    def test_reject_unsigned_accepts_bundle(self) -> None:
        v = RejectUnsignedVerifier().verify(wheel=b"", bundle=b"bundle")
        assert v.verifier == "reject-unsigned"
        assert v.verified is False


class TestBuildVerifier:
    def test_permissive(self) -> None:
        assert isinstance(build_verifier("permissive"), AllowUnsignedVerifier)

    def test_strict(self) -> None:
        assert isinstance(build_verifier("strict"), RejectUnsignedVerifier)

    def test_verify_falls_back_to_reject_when_extra_missing(self) -> None:
        # The `[signing]` extra is not installed in the test venv, so
        # `verify` should transparently degrade to `RejectUnsignedVerifier`
        # instead of blowing up.
        assert isinstance(build_verifier("verify"), RejectUnsignedVerifier)

    def test_unknown_mode_raises(self) -> None:
        with pytest.raises(ValueError, match="unknown signature mode"):
            build_verifier("bogus")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Local artifact store
# ---------------------------------------------------------------------------


class TestLocalArtifactStore:
    @pytest.mark.asyncio
    async def test_put_wheel_writes_and_hashes(self, tmp_path: Path) -> None:
        store = LocalArtifactStore(tmp_path)
        data = b"hello wheel"
        art = await store.put_wheel(
            package="acme-crm",
            version="1.0.0",
            filename="acme_crm-1.0.0-py3-none-any.whl",
            data=data,
        )
        assert art.size == len(data)
        assert len(art.sha256) == 64
        assert art.uri.startswith("file://")
        # Bytes are exactly what we handed in.
        assert await store.open_wheel(art.uri) == data
        # Path is <root>/<package>/<version>/<filename>
        expected = tmp_path / "acme-crm" / "1.0.0" / "acme_crm-1.0.0-py3-none-any.whl"
        assert expected.is_file()

    @pytest.mark.asyncio
    async def test_put_signature_uses_same_layout(self, tmp_path: Path) -> None:
        store = LocalArtifactStore(tmp_path)
        art = await store.put_signature(
            package="acme-crm",
            version="1.0.0",
            filename="acme_crm-1.0.0-py3-none-any.whl.sigstore",
            data=b"bundle",
        )
        assert art.uri.endswith(".sigstore")

    @pytest.mark.asyncio
    async def test_strips_client_supplied_path_components(self, tmp_path: Path) -> None:
        """A malicious filename must not escape the version directory."""

        store = LocalArtifactStore(tmp_path)
        art = await store.put_wheel(
            package="acme-crm",
            version="1.0.0",
            filename="../../etc/passwd",
            data=b"malicious",
        )
        # The file lives under the version dir, not somewhere higher.
        stored = Path(art.uri.removeprefix("file://"))
        assert (tmp_path / "acme-crm" / "1.0.0").resolve() in stored.parents
