"""Structural invariants of the control-plane OpenAPI document.

Runs unconditionally (needs only FastAPI, which is a hard dep). Acts as
the always-on floor of our contract-test surface: even without the
`[contract]` extra installed, we still gate on the OpenAPI document
being well-formed and stable.

The Schemathesis-driven property tests in ``test_openapi_schemathesis``
provide the deeper property-based fuzzing on top of these invariants
and are skipped when the extra isn't installed.
"""

from __future__ import annotations

from typing import Any

import pytest

# ---------------------------------------------------------------------------
# Loader — build the schema once per test module (create_app is cheap but
# the OpenAPI resolver is not).
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def openapi_schema() -> dict[str, Any]:
    from control_plane_api.app import create_app
    from control_plane_api.opa import AllowAllOPAClient
    from control_plane_api.repository import InMemoryRepository

    app = create_app(
        repository=InMemoryRepository(),
        opa_client=AllowAllOPAClient(),
    )
    schema = app.openapi()
    assert isinstance(schema, dict), "openapi() must return a dict"
    return schema


# ---------------------------------------------------------------------------
# Top-level shape
# ---------------------------------------------------------------------------


def test_openapi_version_is_3x(openapi_schema: dict[str, Any]) -> None:
    version = openapi_schema.get("openapi", "")
    assert version.startswith("3."), f"expected OpenAPI 3.x, got {version!r}"


def test_info_block_is_populated(openapi_schema: dict[str, Any]) -> None:
    info = openapi_schema.get("info", {})
    assert info.get("title"), "info.title must be set"
    assert info.get("version"), "info.version must be set"
    # The service description is user-facing (rendered in /docs); it should
    # not be an empty string once we've bothered to write one.
    assert info.get("summary"), "info.summary must be set"


# ---------------------------------------------------------------------------
# Route coverage — the surface we ship in Phase 1.
# ---------------------------------------------------------------------------


# (path, method) tuples we contractually promise. If one of these is renamed
# or deleted, this test fires and forces a conscious decision about the
# API break.
REQUIRED_ROUTES: tuple[tuple[str, str], ...] = (
    ("/healthz", "get"),
    ("/readyz", "get"),
    ("/v1/tenants", "get"),
    ("/v1/tenants", "post"),
    ("/v1/tenants/{tenant_id}", "get"),
    ("/v1/rbac/roles", "get"),
    ("/v1/rbac/roles", "post"),
    ("/v1/rbac/bindings", "get"),
    ("/v1/rbac/bindings", "post"),
    ("/v1/packages", "get"),
    ("/v1/packages", "post"),
    ("/v1/packages/{name}/versions", "get"),
    ("/v1/secrets/refs", "get"),
    ("/v1/secrets/refs", "post"),
    ("/v1/policies/evaluate", "post"),
    # Phase A of the web-console API plan
    # (``docs/web-console/web-console-api-plan.md``): console-friendly aliases and
    # the templates catalogue are contractually part of the surface.
    ("/v1/secret-refs", "get"),
    ("/v1/secret-refs", "post"),
    ("/v1/waves/{graduation_id}:graduate", "post"),
    ("/v1/templates", "get"),
    # Phase B of the web-console API plan: connector instances,
    # runs, waves aggregate, system, PATs. Every route below is
    # required for the MVP console flows in docs/web-console/Web_page.md.
    ("/v1/connectors", "get"),
    ("/v1/connectors", "post"),
    ("/v1/connectors/{instance_id}", "get"),
    ("/v1/connectors/{instance_id}", "patch"),
    ("/v1/connectors/{instance_id}", "delete"),
    ("/v1/connectors/{instance_id}:validate", "post"),
    ("/v1/connectors/{instance_id}:discover", "post"),
    ("/v1/connectors/{instance_id}:plan", "post"),
    ("/v1/connectors/{instance_id}:execute", "post"),
    ("/v1/connectors/{instance_id}:upgrade", "post"),
    ("/v1/connectors/{instance_id}:teardown", "post"),
    ("/v1/connectors/{instance_id}/health", "get"),
    ("/v1/connectors/{instance_id}/checkpoints", "get"),
    ("/v1/runs", "get"),
    ("/v1/runs/{run_id}", "get"),
    ("/v1/runs/{run_id}/events", "get"),
    ("/v1/waves", "get"),
    ("/v1/waves/{graduation_id}", "get"),
    ("/v1/system/version", "get"),
    ("/v1/system/doctor", "get"),
    ("/v1/pats", "get"),
    ("/v1/pats", "post"),
    ("/v1/pats/{pat_id}", "get"),
    ("/v1/pats/{pat_id}:revoke", "post"),
    # Phase D of the web-console API plan: residency overrides,
    # dataset lineage, and quarantine bucket. Full page coverage
    # in ``test_phase_d_console`` -- these entries pin the surface.
    ("/v1/residency/rules", "get"),
    ("/v1/residency/rules", "post"),
    ("/v1/residency/rules/{rule_id}", "get"),
    ("/v1/residency/rules/{rule_id}", "put"),
    ("/v1/residency/rules/{rule_id}", "delete"),
    ("/v1/lineage", "get"),
    ("/v1/lineage/events", "post"),
    ("/v1/lineage/run/{run_id}", "get"),
    ("/v1/quarantine", "get"),
    ("/v1/quarantine", "post"),
    ("/v1/quarantine/{entry_id}", "get"),
    ("/v1/quarantine/{entry_id}:release", "post"),
    ("/v1/quarantine/{entry_id}:purge", "post"),
    )


@pytest.mark.parametrize(("path", "method"), REQUIRED_ROUTES)
def test_required_route_is_exposed(
    openapi_schema: dict[str, Any], path: str, method: str
) -> None:
    paths = openapi_schema.get("paths", {})
    assert path in paths, f"missing path {path!r} in OpenAPI"
    assert method in paths[path], f"missing {method.upper()} on {path!r}"


# ---------------------------------------------------------------------------
# Per-operation invariants
# ---------------------------------------------------------------------------


def _iter_operations(schema: dict[str, Any]):
    """Yield ``(path, method, operation)`` for every declared operation."""

    verbs = {"get", "post", "put", "patch", "delete", "head", "options"}
    for path, item in schema.get("paths", {}).items():
        if not isinstance(item, dict):
            continue
        for method, op in item.items():
            if method in verbs and isinstance(op, dict):
                yield path, method, op


def test_every_operation_has_operation_id(openapi_schema: dict[str, Any]) -> None:
    missing: list[str] = []
    for path, method, op in _iter_operations(openapi_schema):
        if not op.get("operationId"):
            missing.append(f"{method.upper()} {path}")
    assert not missing, (
        "operationId is required on every operation "
        "(needed for stable code-gen and Schemathesis targeting): "
        f"missing on {missing}"
    )


def test_operation_ids_are_unique(openapi_schema: dict[str, Any]) -> None:
    seen: dict[str, str] = {}
    for path, method, op in _iter_operations(openapi_schema):
        op_id = op.get("operationId")
        if op_id is None:
            continue
        location = f"{method.upper()} {path}"
        if op_id in seen:
            pytest.fail(
                f"duplicate operationId {op_id!r}: {seen[op_id]} vs {location}"
            )
        seen[op_id] = location


def test_every_operation_has_a_2xx_response(openapi_schema: dict[str, Any]) -> None:
    bad: list[str] = []
    for path, method, op in _iter_operations(openapi_schema):
        responses = op.get("responses", {})
        if not any(code.startswith("2") for code in responses):
            bad.append(f"{method.upper()} {path}")
    assert not bad, f"operations without a 2xx response: {bad}"


def test_mutating_ops_declare_validation_error_response(
    openapi_schema: dict[str, Any],
) -> None:
    """FastAPI auto-adds 422 for any op with a validated body/query.

    We rely on that in the client SDK, so pin it explicitly. Skip mutating
    ops that take no parameters and no body (they have no way to 422).
    """

    bad: list[str] = []
    for path, method, op in _iter_operations(openapi_schema):
        if method not in {"post", "put", "patch"}:
            continue
        has_body = "requestBody" in op
        has_params = bool(op.get("parameters"))
        if not (has_body or has_params):
            continue
        if "422" not in op.get("responses", {}):
            bad.append(f"{method.upper()} {path}")
    assert not bad, (
        f"mutating operations must declare a 422 response for validation errors: {bad}"
    )


def test_path_parameters_are_typed(openapi_schema: dict[str, Any]) -> None:
    for path, method, op in _iter_operations(openapi_schema):
        for param in op.get("parameters", []):
            if param.get("in") != "path":
                continue
            assert param.get("required") is True, (
                f"{method.upper()} {path}: path param "
                f"{param.get('name')!r} must be required"
            )
            schema = param.get("schema") or {}
            assert schema.get("type") or schema.get("$ref"), (
                f"{method.upper()} {path}: path param "
                f"{param.get('name')!r} must declare a schema type"
            )


# ---------------------------------------------------------------------------
# Component / $ref hygiene
# ---------------------------------------------------------------------------


def _walk_refs(node: Any):
    """Yield every ``$ref`` string reachable from ``node``."""

    if isinstance(node, dict):
        for k, v in node.items():
            if k == "$ref" and isinstance(v, str):
                yield v
            else:
                yield from _walk_refs(v)
    elif isinstance(node, list):
        for item in node:
            yield from _walk_refs(item)


def _resolve_ref(schema: dict[str, Any], ref: str) -> Any:
    assert ref.startswith("#/"), f"only local refs are supported here, got {ref!r}"
    node: Any = schema
    for part in ref.lstrip("#/").split("/"):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def test_all_refs_resolve(openapi_schema: dict[str, Any]) -> None:
    dangling: list[str] = []
    for ref in _walk_refs(openapi_schema):
        if _resolve_ref(openapi_schema, ref) is None:
            dangling.append(ref)
    assert not dangling, f"dangling $refs in OpenAPI document: {sorted(set(dangling))}"


def test_error_schema_has_expected_shape(openapi_schema: dict[str, Any]) -> None:
    """`ProblemDetail` is our error DTO — make sure it stayed in the schema.

    FastAPI's own `HTTPValidationError` is separate and already tested by
    ``test_mutating_ops_declare_validation_error_response``.
    """

    components = openapi_schema.get("components", {}).get("schemas", {})
    problem = components.get("ProblemDetail")
    assert problem is not None, "ProblemDetail schema must be published"
    required = set(problem.get("required", []))
    assert {"title", "detail"} <= required, (
        f"ProblemDetail must require title+detail; got required={required}"
    )
