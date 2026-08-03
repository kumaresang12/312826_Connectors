"""HTTP smoke tests for the proxy.

Goal: prove the FastAPI wiring correctly delegates to the store and
the compat engine. Deep policy corner cases live in ``test_compat``.
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient


ORDER_V1 = {
    "type": "object",
    "required": ["id", "amount"],
    "properties": {
        "id": {"type": "string"},
        "amount": {"type": "number"},
    },
}


class TestHealth:
    async def test_healthz(self, client: AsyncClient) -> None:
        resp = await client.get("/v1/healthz")
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"

    async def test_readyz_reports_backend_and_subject_count(
        self, client: AsyncClient
    ) -> None:
        resp = await client.get("/v1/readyz")
        assert resp.status_code == 200
        body = resp.json()
        assert body["backend"] == "InMemorySubjectStore"
        assert body["subjects"] == 0


class TestSubjectLifecycle:
    async def test_register_first_version_creates_v1(
        self, client: AsyncClient
    ) -> None:
        resp = await client.post(
            "/v1/subjects/orders-value/versions",
            json={"schema": ORDER_V1},
        )
        assert resp.status_code == 201, resp.text
        body = resp.json()
        assert body == {
            "subject": "orders-value",
            "version": 1,
            "schema_type": "json",
        }

    async def test_register_compatible_v2_bumps_version(
        self, client: AsyncClient
    ) -> None:
        await client.post(
            "/v1/subjects/orders-value/versions",
            json={"schema": ORDER_V1},
        )
        v2 = {
            **ORDER_V1,
            "properties": {
                **ORDER_V1["properties"],
                "note": {"type": "string"},
            },
        }
        resp = await client.post(
            "/v1/subjects/orders-value/versions",
            json={"schema": v2},
        )
        assert resp.status_code == 201
        assert resp.json()["version"] == 2

    async def test_register_incompatible_returns_409_with_violations(
        self, client: AsyncClient
    ) -> None:
        await client.post(
            "/v1/subjects/orders-value/versions",
            json={"schema": ORDER_V1},
        )
        breaking = {
            "type": "object",
            "required": ["id"],
            "properties": {"id": {"type": "string"}},
        }
        resp = await client.post(
            "/v1/subjects/orders-value/versions",
            json={"schema": breaking},
        )
        assert resp.status_code == 409
        # Under the shared ``cf_http.install_problem_detail_handler``
        # (Phase A of the console-gateway plan), non-2xx bodies use the
        # ``ProblemDetail`` shape: ``detail`` is a string and any
        # structured payload passed to ``HTTPException(detail=...)``
        # lands under ``extra.errors``.
        body = resp.json()
        errors = body["extra"]["errors"]
        assert errors["message"] == "incompatible schema"
        kinds = {v["kind"] for v in errors["violations"]}
        assert "field_removed" in kinds

    async def test_dry_run_compat_does_not_persist(
        self, client: AsyncClient
    ) -> None:
        await client.post(
            "/v1/subjects/orders-value/versions",
            json={"schema": ORDER_V1},
        )
        breaking = {"type": "object", "required": ["id"], "properties": {"id": {"type": "string"}}}
        resp = await client.post(
            "/v1/subjects/orders-value/compatibility/latest",
            json={"schema": breaking},
        )
        assert resp.status_code == 200
        assert resp.json()["is_compatible"] is False

        # Nothing new persisted.
        versions = (await client.get("/v1/subjects/orders-value/versions")).json()
        assert versions == [1]

    async def test_dry_run_against_unknown_subject_is_trivially_compatible(
        self, client: AsyncClient
    ) -> None:
        resp = await client.post(
            "/v1/subjects/does-not-exist/compatibility/latest",
            json={"schema": ORDER_V1},
        )
        assert resp.status_code == 200
        assert resp.json()["is_compatible"] is True

    async def test_get_version_latest_and_by_id(self, client: AsyncClient) -> None:
        await client.post(
            "/v1/subjects/orders-value/versions",
            json={"schema": ORDER_V1},
        )
        latest = await client.get("/v1/subjects/orders-value/versions/latest")
        one = await client.get("/v1/subjects/orders-value/versions/1")
        assert latest.status_code == 200
        assert one.status_code == 200
        assert latest.json() == one.json()
        assert latest.json()["schema"] == ORDER_V1

    async def test_list_versions_for_unknown_subject_is_404(
        self, client: AsyncClient
    ) -> None:
        resp = await client.get("/v1/subjects/nope/versions")
        assert resp.status_code == 404


class TestSubjectConfig:
    async def test_get_config_defaults_to_settings_when_unset(
        self, client: AsyncClient
    ) -> None:
        resp = await client.get("/v1/subjects/orders-value/config")
        assert resp.status_code == 200
        assert resp.json()["compatibility"] == "backward"

    async def test_override_makes_register_permissive(
        self, client: AsyncClient
    ) -> None:
        # Under 'none' even removing a field is fine.
        await client.put(
            "/v1/subjects/orders-value/config",
            json={"compatibility": "none"},
        )
        await client.post(
            "/v1/subjects/orders-value/versions",
            json={"schema": ORDER_V1},
        )
        breaking = {"type": "object", "required": ["id"], "properties": {"id": {"type": "string"}}}
        resp = await client.post(
            "/v1/subjects/orders-value/versions",
            json={"schema": breaking},
        )
        assert resp.status_code == 201, resp.text


class TestInputValidation:
    async def test_missing_schema_is_422(self, client: AsyncClient) -> None:
        resp = await client.post("/v1/subjects/x/versions", json={})
        assert resp.status_code == 422

    @pytest.mark.parametrize("subject", ["", "  "])
    async def test_empty_subject_is_404(
        self, client: AsyncClient, subject: str
    ) -> None:
        # FastAPI itself rejects empty path segments — assert on the
        # behaviour rather than the specific code so we notice if the
        # framework's routing rules shift.
        resp = await client.get(f"/v1/subjects/{subject}/versions")
        assert resp.status_code in (404, 422)