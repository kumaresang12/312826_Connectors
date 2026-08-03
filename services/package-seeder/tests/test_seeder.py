"""Tests for the Phase 5.6.1 package-seeder.

Every test drives ``run_seed`` against a live control-plane-api
composed in-process with an ``httpx.ASGITransport``. That means the
tests exercise the real router, real state machine, and real
repository — no HTTP mock — so a regression in the control plane's
lifecycle contract fails these tests too.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from cf_core import PackageLifecycle
from control_plane_api.app import create_app
from control_plane_api.artifacts import LocalArtifactStore
from control_plane_api.opa import AllowAllOPAClient
from control_plane_api.repository import InMemoryRepository, Repository
from control_plane_api.signing import AllowUnsignedVerifier
from package_seeder.seeder import (
    SeedOutcome,
    build_seed_manifest,
    ensure_tenant,
    run_seed,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def repository() -> Repository:
    return InMemoryRepository()


@pytest.fixture
def app(tmp_path: Path, repository: Repository) -> Any:
    return create_app(
        repository=repository,
        opa_client=AllowAllOPAClient(),
        artifact_store=LocalArtifactStore(tmp_path / "artifacts"),
        signature_verifier=AllowUnsignedVerifier(),
    )


@pytest_asyncio.fixture
async def client(app: Any):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://testserver",
        headers={"X-CF-Principal": "spiffe://test/package-seeder"},
    ) as ac:
        yield ac


# ---------------------------------------------------------------------------
# Manifest source
# ---------------------------------------------------------------------------


class TestManifestSource:
    """The seed manifest is exactly what the bundled connector's spec() returns."""

    async def test_returns_salesforce_orders(self) -> None:
        manifest = await build_seed_manifest()
        assert manifest.name == "salesforce-orders"
        # Version is fetched from the connector; assert it's a proper
        # semver-shaped string so the seeder never publishes a placeholder.
        assert manifest.version.count(".") == 2

    async def test_declares_at_least_one_capability(self) -> None:
        manifest = await build_seed_manifest()
        assert len(manifest.capabilities) >= 1


# ---------------------------------------------------------------------------
# End-to-end sequence
# ---------------------------------------------------------------------------


class TestHappyPath:
    """Fresh stack -> published version row visible on the catalog."""

    async def test_publishes_salesforce_orders(
        self, client: httpx.AsyncClient, repository: Repository
    ) -> None:
        result = await run_seed(client, max_attempts=3, base_backoff=0.01)

        assert result.outcome is SeedOutcome.PUBLISHED
        assert result.package_name == "salesforce-orders"

        # Assert against the repo directly — the seeder's success is
        # only meaningful if the row actually landed with lifecycle
        # PUBLISHED, not just because the HTTP call returned 200.
        versions = await repository.list_versions("salesforce-orders")
        assert len(versions) == 1
        assert versions[0].lifecycle is PackageLifecycle.PUBLISHED

    async def test_ends_visible_on_public_list(
        self, client: httpx.AsyncClient
    ) -> None:
        await run_seed(client, max_attempts=3, base_backoff=0.01)

        # The console filters ``GET /v1/packages?state=PUBLISHED``.
        # Even without the filter, the row must appear on the list.
        listed = (await client.get("/v1/packages")).json()
        names = {row["name"] for row in listed}
        assert "salesforce-orders" in names


class TestIdempotency:
    """Re-running the seeder against an already-seeded stack is a no-op."""

    async def test_second_run_returns_already_published(
        self, client: httpx.AsyncClient
    ) -> None:
        first = await run_seed(client, max_attempts=3, base_backoff=0.01)
        assert first.outcome is SeedOutcome.PUBLISHED

        second = await run_seed(client, max_attempts=3, base_backoff=0.01)
        assert second.outcome is SeedOutcome.ALREADY_PUBLISHED
        assert second.package_name == first.package_name
        assert second.version == first.version

    async def test_resumes_from_partial_seed(
        self, client: httpx.AsyncClient, repository: Repository
    ) -> None:
        """Simulate a crash after upload but before lifecycle advance.

        The upload leaves the row at DRAFT; a second full seed must
        walk it the rest of the way to PUBLISHED.
        """
        manifest = await build_seed_manifest()
        payload = {"manifest": manifest.model_dump(mode="json")}
        upload = await client.post("/v1/packages", json=payload)
        assert upload.status_code == httpx.codes.CREATED
        # State is DRAFT here — no lifecycle transition happened yet.
        versions = await repository.list_versions(manifest.name)
        assert versions[0].lifecycle is PackageLifecycle.DRAFT

        result = await run_seed(client, max_attempts=3, base_backoff=0.01)

        assert result.outcome in {SeedOutcome.PUBLISHED, SeedOutcome.ALREADY_PUBLISHED}
        versions = await repository.list_versions(manifest.name)
        assert versions[0].lifecycle is PackageLifecycle.PUBLISHED


# ---------------------------------------------------------------------------
# Retry / transient failures
# ---------------------------------------------------------------------------


class TestTransientRetry:
    """A flaky control plane that recovers should not fail the seed."""

    async def test_retries_upload_on_503(self, app: Any) -> None:
        """First N POSTs return 503, then the request reaches the real app.

        We wire a tiny wrapping transport that surfaces the transient
        error a fixed number of times before delegating to the ASGI
        transport.
        """

        real = httpx.ASGITransport(app=app)
        remaining = {"n": 2}

        class _FlakyTransport(httpx.AsyncBaseTransport):
            async def handle_async_request(
                self, request: httpx.Request
            ) -> httpx.Response:
                is_target_upload = (
                    request.method == "POST"
                    and request.url.path == "/v1/packages"
                )
                if is_target_upload and remaining["n"] > 0:
                    remaining["n"] -= 1
                    return httpx.Response(503, json={"detail": "not ready"})
                return await real.handle_async_request(request)

        async with httpx.AsyncClient(
            transport=_FlakyTransport(),
            base_url="http://testserver",
            headers={"X-CF-Principal": "spiffe://test/package-seeder"},
        ) as flaky:
            result = await run_seed(flaky, max_attempts=10, base_backoff=0.001)

        assert result.outcome is SeedOutcome.PUBLISHED
        # The upload took 3 tries (2 x 503 + 1 x 201); every downstream
        # call to the ASGI app took 1. attempts counts the *stages*
        # not the HTTP calls, so we assert on the state, not the count.
        assert remaining["n"] == 0


# ---------------------------------------------------------------------------
# CLI entrypoint contract (Docker healthcheck)
# ---------------------------------------------------------------------------


class TestEntrypointContract:
    """``python -m package_seeder --check`` must exit 0 without I/O."""

    def test_check_flag_exits_zero(self) -> None:
        from package_seeder.__main__ import main

        assert main(["--check"]) == 0

    def test_help_flag_exits_zero(self) -> None:
        from package_seeder.__main__ import main

        with pytest.raises(SystemExit) as ei:
            main(["--help"])
        assert ei.value.code == 0


# ---------------------------------------------------------------------------
# Tenant bootstrap
# ---------------------------------------------------------------------------


class TestTenantBootstrap:
    """`ensure_tenant` is idempotent and creates the row on a fresh stack."""

    async def test_creates_missing_tenant(
        self, client: httpx.AsyncClient, repository: Repository
    ) -> None:
        created = await ensure_tenant(
            client,
            tenant_id="dev",
            display_name="Local dev",
            max_attempts=3,
            base_backoff=0.01,
        )
        assert created is True
        row = await repository.get_tenant("dev")
        assert row is not None
        assert row.display_name == "Local dev"

    async def test_second_call_is_a_noop(
        self, client: httpx.AsyncClient
    ) -> None:
        first = await ensure_tenant(
            client, tenant_id="dev", display_name="Local dev",
            max_attempts=3, base_backoff=0.01,
        )
        second = await ensure_tenant(
            client, tenant_id="dev", display_name="Local dev",
            max_attempts=3, base_backoff=0.01,
        )
        assert (first, second) == (True, False)
