"""Fixtures shared by all control-plane tests."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from cf_core import (
    Capability,
    CapabilityMode,
    ConfigField,
    ConfigSchema,
    ConnectorPackage,
    DeliverySemantic,
)
from control_plane_api.app import create_app
from control_plane_api.artifacts import ArtifactStore, LocalArtifactStore
from control_plane_api.opa import AllowAllOPAClient
from control_plane_api.repository import InMemoryRepository, Repository
from control_plane_api.signing import AllowUnsignedVerifier, SignatureVerifier
from httpx import ASGITransport, AsyncClient


@pytest.fixture
def repository() -> Repository:
    return InMemoryRepository()


@pytest.fixture
def artifact_store(tmp_path: Path) -> ArtifactStore:
    return LocalArtifactStore(tmp_path / "artifacts")


@pytest.fixture
def signature_verifier() -> SignatureVerifier:
    return AllowUnsignedVerifier()


@pytest.fixture
def app(
    repository: Repository,
    artifact_store: ArtifactStore,
    signature_verifier: SignatureVerifier,
):
    return create_app(
        repository=repository,
        opa_client=AllowAllOPAClient(),
        artifact_store=artifact_store,
        signature_verifier=signature_verifier,
    )


@pytest_asyncio.fixture
async def client(app: Any) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac


@pytest.fixture
def sample_manifest_factory() -> Iterator[Any]:
    """Factory that returns a fresh valid `ConnectorPackage` per call.

    Kept as a factory (not a single fixture value) so tests can freely
    tweak version / capabilities to exercise the compat checker.
    """

    def _make(
        *,
        name: str = "acme-crm",
        version: str = "1.0.0",
        capabilities: tuple[Capability, ...] | None = None,
        fields: tuple[ConfigField, ...] | None = None,
    ) -> ConnectorPackage:
        caps = capabilities if capabilities is not None else (
            Capability(
                name="list_contacts",
                display_name="List contacts",
                description="Enumerate contacts.",
                mode=CapabilityMode.BATCH,
                delivery_semantic=DeliverySemantic.AT_LEAST_ONCE,
            ),
        )
        cfg_fields = fields if fields is not None else (
            ConfigField(name="base_url", type="string", required=True),
        )
        return ConnectorPackage(
            name=name,
            version=version,
            display_name="ACME CRM",
            description="Test connector.",
            vendor="ACME",
            config_schema=ConfigSchema(fields=cfg_fields),
            capabilities=caps,
            min_sdk_version="0.1.0",
        )

    yield _make