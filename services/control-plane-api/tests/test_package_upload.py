"""Tests for the multipart `POST /v1/packages` publish path.

These tests build a synthetic PEP 427 wheel entirely in memory (no
build toolchain required) so the upload path can be exercised without
touching pip / hatchling. The wheel contains just enough structure to
be a valid zip with a `connector.yaml` at its root.
"""

from __future__ import annotations

import io
import json
import zipfile
from typing import Any

import pytest
from cf_core import ConnectorPackage
from control_plane_api.app import create_app
from control_plane_api.opa import AllowAllOPAClient
from control_plane_api.repository import InMemoryRepository
from control_plane_api.signing import RejectUnsignedVerifier
from httpx import ASGITransport, AsyncClient

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def build_wheel(
    *,
    manifest: ConnectorPackage,
    distribution: str | None = None,
    version: str | None = None,
    include_manifest: bool = True,
    extra_files: dict[str, bytes] | None = None,
) -> tuple[str, bytes]:
    """Return `(filename, bytes)` for a minimal but valid connector wheel."""

    dist = distribution or manifest.name.replace("-", "_")
    ver = version or manifest.version
    filename = f"{dist}-{ver}-py3-none-any.whl"

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        if include_manifest:
            zf.writestr(
                "connector.yaml",
                json.dumps(manifest.model_dump(mode="json")),
            )
        zf.writestr(
            f"{dist}-{ver}.dist-info/METADATA",
            f"Metadata-Version: 2.1\nName: {dist}\nVersion: {ver}\n",
        )
        zf.writestr(
            f"{dist}-{ver}.dist-info/WHEEL",
            "Wheel-Version: 1.0\nGenerator: cf-tests\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        for name, data in (extra_files or {}).items():
            zf.writestr(name, data)
    return filename, buf.getvalue()


def _manifest_part(manifest: ConnectorPackage) -> tuple[str, bytes, str]:
    """Encode the manifest as a JSON multipart file part."""

    return (
        "manifest.json",
        json.dumps({"manifest": manifest.model_dump(mode="json")}).encode("utf-8"),
        "application/json",
    )


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


async def test_multipart_upload_persists_wheel_and_records_metadata(
    client: AsyncClient, sample_manifest_factory: Any, artifact_store: Any
) -> None:
    manifest = sample_manifest_factory()
    filename, wheel_bytes = build_wheel(manifest=manifest)

    r = await client.post(
        "/v1/packages",
        files={
            "manifest": _manifest_part(manifest),
            "wheel": (filename, wheel_bytes, "application/octet-stream"),
        },
    )
    assert r.status_code == 201, r.text
    body = r.json()
    v = body["version"]
    assert v["wheel_filename"] == filename
    assert v["wheel_size"] == len(wheel_bytes)
    assert v["wheel_sha256"] and len(v["wheel_sha256"]) == 64
    assert v["wheel_uri"].startswith("file://")
    # No bundle attached -> permissive verifier says verified=False.
    assert v["signature_verified"] is False
    assert v["signature_verifier"] == "allow-unsigned"
    assert v["signature_bundle_uri"] is None

    # The listing endpoint surfaces the version too.
    listing = await client.get(f"/v1/packages/{manifest.name}/versions")
    assert listing.status_code == 200
    assert [it["version"] for it in listing.json()] == [manifest.version]

    # Artifact bytes actually landed on disk.
    stored = await artifact_store.open_wheel(v["wheel_uri"])
    assert stored == wheel_bytes


async def test_multipart_upload_with_signature_bundle(
    client: AsyncClient, sample_manifest_factory: Any
) -> None:
    manifest = sample_manifest_factory()
    filename, wheel_bytes = build_wheel(manifest=manifest)
    r = await client.post(
        "/v1/packages",
        files={
            "manifest": _manifest_part(manifest),
            "wheel": (filename, wheel_bytes, "application/octet-stream"),
            "signature": (f"{filename}.sigstore", b"fake-bundle", "application/json"),
        },
    )
    assert r.status_code == 201, r.text
    v = r.json()["version"]
    assert v["signature_bundle_uri"] is not None
    assert v["signature_bundle_uri"].startswith("file://")
    # Permissive verifier still says not-verified, but records the bundle.
    assert v["signature_verified"] is False


# ---------------------------------------------------------------------------
# Rejection paths
# ---------------------------------------------------------------------------


async def test_rejects_wheel_filename_that_disagrees_with_manifest(
    client: AsyncClient, sample_manifest_factory: Any
) -> None:
    manifest = sample_manifest_factory(name="acme-crm", version="1.0.0")
    # Build the wheel bytes correctly, then hand it in under a wrong filename.
    _, wheel_bytes = build_wheel(manifest=manifest)
    r = await client.post(
        "/v1/packages",
        files={
            "manifest": _manifest_part(manifest),
            "wheel": ("other_pkg-1.0.0-py3-none-any.whl", wheel_bytes, "application/octet-stream"),
        },
    )
    assert r.status_code == 400
    assert "does not match" in r.text or "declares" in r.text


async def test_rejects_wheel_with_bad_filename(
    client: AsyncClient, sample_manifest_factory: Any
) -> None:
    manifest = sample_manifest_factory()
    _, wheel_bytes = build_wheel(manifest=manifest)
    r = await client.post(
        "/v1/packages",
        files={
            "manifest": _manifest_part(manifest),
            "wheel": ("not-a-wheel.zip", wheel_bytes, "application/octet-stream"),
        },
    )
    assert r.status_code == 400
    assert "PEP 427" in r.text


async def test_rejects_wheel_missing_connector_yaml(
    client: AsyncClient, sample_manifest_factory: Any
) -> None:
    manifest = sample_manifest_factory()
    filename, wheel_bytes = build_wheel(manifest=manifest, include_manifest=False)
    r = await client.post(
        "/v1/packages",
        files={
            "manifest": _manifest_part(manifest),
            "wheel": (filename, wheel_bytes, "application/octet-stream"),
        },
    )
    assert r.status_code == 400
    assert "connector.yaml" in r.text


async def test_rejects_wheel_when_bundled_manifest_disagrees(
    client: AsyncClient, sample_manifest_factory: Any
) -> None:
    declared = sample_manifest_factory(name="acme-crm", version="1.0.0")
    # Build a wheel whose bundled manifest is for a *different* version.
    bundled = sample_manifest_factory(name="acme-crm", version="1.0.1")
    filename, wheel_bytes = build_wheel(
        manifest=bundled,
        distribution="acme_crm",
        version="1.0.0",  # filename matches declared, bundled differs
    )
    r = await client.post(
        "/v1/packages",
        files={
            "manifest": _manifest_part(declared),
            "wheel": (filename, wheel_bytes, "application/octet-stream"),
        },
    )
    assert r.status_code == 400
    assert "connector.yaml inside the wheel" in r.text


async def test_rejects_missing_wheel_part(
    client: AsyncClient, sample_manifest_factory: Any
) -> None:
    manifest = sample_manifest_factory()
    r = await client.post(
        "/v1/packages",
        files={"manifest": _manifest_part(manifest)},
    )
    assert r.status_code == 400
    assert "'wheel' file part" in r.text


async def test_rejects_missing_manifest_part(
    client: AsyncClient, sample_manifest_factory: Any
) -> None:
    manifest = sample_manifest_factory()
    filename, wheel_bytes = build_wheel(manifest=manifest)
    r = await client.post(
        "/v1/packages",
        files={
            "wheel": (filename, wheel_bytes, "application/octet-stream"),
        },
    )
    assert r.status_code == 400
    assert "'manifest' JSON part" in r.text


async def test_rejects_empty_wheel(
    client: AsyncClient, sample_manifest_factory: Any
) -> None:
    manifest = sample_manifest_factory()
    filename = f"{manifest.name.replace('-', '_')}-{manifest.version}-py3-none-any.whl"
    r = await client.post(
        "/v1/packages",
        files={
            "manifest": _manifest_part(manifest),
            "wheel": (filename, b"", "application/octet-stream"),
        },
    )
    assert r.status_code == 400
    assert "empty" in r.text


async def test_backward_incompatible_upload_rejected(
    client: AsyncClient, sample_manifest_factory: Any
) -> None:
    """The multipart path must honour the same SemVer + compat gate as JSON."""

    # Seed a v1.0.0.
    v1 = sample_manifest_factory(version="1.0.0")
    fn1, w1 = build_wheel(manifest=v1)
    r = await client.post(
        "/v1/packages",
        files={
            "manifest": _manifest_part(v1),
            "wheel": (fn1, w1, "application/octet-stream"),
        },
    )
    assert r.status_code == 201, r.text

    # Now try to publish an incompatible change under the same major
    # version: remove all capabilities. `compat.enforce` should refuse
    # this at the router before we even persist the artifact.
    from cf_core import Capability, CapabilityMode, DeliverySemantic

    v11 = sample_manifest_factory(
        version="1.0.1",
        capabilities=(
            Capability(
                name="different_cap",
                display_name="Different",
                description="Not the same.",
                mode=CapabilityMode.BATCH,
                delivery_semantic=DeliverySemantic.AT_LEAST_ONCE,
            ),
        ),
    )
    fn2, w2 = build_wheel(manifest=v11)
    r = await client.post(
        "/v1/packages",
        files={
            "manifest": _manifest_part(v11),
            "wheel": (fn2, w2, "application/octet-stream"),
        },
    )
    assert r.status_code == 409, r.text


# ---------------------------------------------------------------------------
# Signature-mode toggle
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_strict_mode_rejects_unsigned_upload(
    sample_manifest_factory: Any, tmp_path: Any
) -> None:
    """A `RejectUnsignedVerifier` app refuses a wheel without a bundle."""

    from control_plane_api.artifacts import LocalArtifactStore

    app = create_app(
        repository=InMemoryRepository(),
        opa_client=AllowAllOPAClient(),
        artifact_store=LocalArtifactStore(tmp_path / "artifacts"),
        signature_verifier=RejectUnsignedVerifier(),
    )
    manifest = sample_manifest_factory()
    filename, wheel_bytes = build_wheel(manifest=manifest)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        r = await ac.post(
            "/v1/packages",
            files={
                "manifest": _manifest_part(manifest),
                "wheel": (filename, wheel_bytes, "application/octet-stream"),
            },
        )
        assert r.status_code == 400
        assert "strict mode" in r.text


@pytest.mark.asyncio
async def test_strict_mode_accepts_signed_upload(
    sample_manifest_factory: Any, tmp_path: Any
) -> None:
    from control_plane_api.artifacts import LocalArtifactStore

    app = create_app(
        repository=InMemoryRepository(),
        opa_client=AllowAllOPAClient(),
        artifact_store=LocalArtifactStore(tmp_path / "artifacts"),
        signature_verifier=RejectUnsignedVerifier(),
    )
    manifest = sample_manifest_factory()
    filename, wheel_bytes = build_wheel(manifest=manifest)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        r = await ac.post(
            "/v1/packages",
            files={
                "manifest": _manifest_part(manifest),
                "wheel": (filename, wheel_bytes, "application/octet-stream"),
                "signature": (f"{filename}.sigstore", b"fake-bundle", "application/json"),
            },
        )
        assert r.status_code == 201, r.text
        v = r.json()["version"]
        assert v["signature_verifier"] == "reject-unsigned"
        assert v["signature_bundle_uri"] is not None