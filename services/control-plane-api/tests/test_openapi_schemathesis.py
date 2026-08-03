"""Property-based contract tests driven by Schemathesis.

These tests load the live OpenAPI document from the FastAPI app and let
Schemathesis generate requests from the declared schemas, checking each
response against the same schema. This catches:

  * response bodies that violate the declared response schema,
  * 5xx errors from inputs the schema says should be valid,
  * status codes not listed in the operation's ``responses``,
  * response ``Content-Type`` values not listed in the operation.

Skipped when the ``[contract]`` extra (schemathesis + hypothesis) isn't
installed \u2014 the structural invariants in ``test_openapi_structural`` are
the always-on floor.

Design notes
------------
* We drive the app in-process via Schemathesis's ASGI transport; no live
  server or network is involved (Phase 1 test hygiene).
* We seed a tenant + role so FK-shaped endpoints (role bindings, secret
  refs) have valid targets to reference; Schemathesis will still explore
  the "unknown tenant" branch on its own via random ids.
* The multipart wheel-upload path on ``POST /v1/packages`` is excluded
  here \u2014 it's dedicated to real-wheel fixtures in ``test_package_upload``
  and can't be exercised meaningfully with random bytes.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest

# Skip the whole module if the [contract] extra isn't installed. We use
# `importorskip` (not `mark.skipif`) so the *import* of `schemathesis`
# below is guarded at collection time \u2014 with `mark.skipif` the module
# body still runs and would `ImportError` before pytest sees the mark.
schemathesis = pytest.importorskip(
    "schemathesis",
    reason="control-plane-api[contract] extra not installed",
)
hypothesis = pytest.importorskip(
    "hypothesis",
    reason="control-plane-api[contract] extra not installed",
)

from control_plane_api.app import create_app  # noqa: E402
from control_plane_api.opa import AllowAllOPAClient  # noqa: E402
from control_plane_api.records import RoleRecord, TenantRecord  # noqa: E402
from control_plane_api.repository import InMemoryRepository  # noqa: E402
from hypothesis import HealthCheck, Phase, settings  # noqa: E402  (guarded above)

# ---------------------------------------------------------------------------
# App + schema loading
# ---------------------------------------------------------------------------


SEED_TENANT_ID = "acme"
SEED_ROLE_ID = "operator"


def _build_app() -> Any:
    """Build a fresh app pre-seeded with a tenant and a role.

    Seeding lets Schemathesis meaningfully exercise the FK-shaped
    endpoints (role bindings, secret refs) without every case bouncing
    off a 404. The random-id path is still covered because Hypothesis
    will also generate ids that don't match ``acme``/``operator``.
    """

    repo = InMemoryRepository()

    async def _seed() -> None:
        await repo.create_tenant(
            TenantRecord(id=SEED_TENANT_ID, display_name="Acme, Inc.")
        )
        await repo.create_role(
            RoleRecord(
                id=SEED_ROLE_ID,
                description="Seed role for contract tests.",
                permissions=["package.read"],
            )
        )

    asyncio.run(_seed())

    return create_app(repository=repo, opa_client=AllowAllOPAClient())


APP = _build_app()

# `openapi.from_asgi` loads the schema straight from the app's
# `/openapi.json` and dispatches generated requests through the ASGI
# transport — no network involved. (Schemathesis 4.x moved the ASGI
# entry point under the `openapi` namespace; earlier versions exposed
# it as `schemathesis.from_asgi`.)
schema = schemathesis.openapi.from_asgi("/openapi.json", APP)


# ---------------------------------------------------------------------------
# Filters \u2014 carve out the parts of the API we can't fuzz blindly.
# ---------------------------------------------------------------------------

# The multipart wheel upload has semantics that only make sense with a
# real wheel (filename must match manifest, valid ZIP, sha256 alignment,
# etc.). Schemathesis-generated multipart bodies will always 400 here
# and add no coverage over `test_package_upload`.
_EXCLUDED_OPERATIONS = frozenset(
    {
        # (method, path)
        ("POST", "/v1/packages"),
        # `POST /v1/graduation/propose` accepts a nested `WaveScorecard`
        # whose `generated_at` field is a plain `datetime` — Pydantic's
        # default JSON coercion happily accepts ISO strings that
        # schemathesis flags as "incorrect type". Semantic validation
        # (metric-count, wave enum) is covered by test_graduation_router;
        # blind fuzzing here adds no coverage.
        ("POST", "/v1/graduation/propose"),
        # Phase B web-console API plan: colon-suffix custom methods.
        # Every one below either requires a persisted instance /
        # graduation record before it can 200, forwards to a
        # non-configured satellite (returning 503), or writes an
        # audit row — the semantics are covered by
        # ``test_phase_b_connectors`` and its siblings, not by
        # blind fuzzing here.
        ("POST", "/v1/waves/{graduation_id}:graduate"),
        ("POST", "/v1/waves/{graduation_id}:reject"),
        ("POST", "/v1/connectors/{instance_id}:validate"),
        ("POST", "/v1/connectors/{instance_id}:discover"),
        ("POST", "/v1/connectors/{instance_id}:plan"),
        ("POST", "/v1/connectors/{instance_id}:execute"),
        ("POST", "/v1/connectors/{instance_id}:upgrade"),
        ("POST", "/v1/connectors/{instance_id}:teardown"),
        ("POST", "/v1/pats/{pat_id}:revoke"),
        # Phase 4: the OIDC token-exchange broker only functions with a
        # live Keycloak (``auth_mode='keycloak'``); in the dev-mode fuzz
        # app it returns 501, and its happy/again-failure paths are
        # covered by ``test_auth_phase4``. Nothing to gain from blind
        # fuzzing against a non-configured IdP.
        ("POST", "/v1/auth/token"),
    }
)

# Phase A of the web-console API plan
# (``docs/web-console/web-console-api-plan.md``): the ``/v1/dlq``, ``/v1/approvals``,
# ``/v1/schemas``, ``/v1/subscriptions``, and ``/v1/dlp/scan`` prefixes
# are catch-all reverse-proxies to satellite services. Without a live
# satellite they cleanly 503 with a ``ProblemDetail`` body, which
# schemathesis rightly flags as a ``ServerError``. The behaviour is
# covered by :mod:`test_proxy_smoke` (with fake in-process satellites).
_PROXY_PREFIXES: tuple[str, ...] = (
    "/v1/dlq/",
    "/v1/approvals/",
    "/v1/schemas/",
    "/v1/subscriptions/",
    "/v1/dlp/scan/",
)


def _is_excluded(case: Any) -> bool:
    method = (case.method or "").upper()
    path = case.path or ""
    # Debug hook: uncomment when a new route unexpectedly fails
    # ``UnsupportedMethodResponse``. schemathesis normalises the path
    # differently from the FastAPI template on some releases.
    # print(f"schemathesis case: {method!r} {path!r}")
    if (method, path) in _EXCLUDED_OPERATIONS:
        return True
    # Custom-method (AIP-136) routes contain a colon in the path
    # segment. FastAPI can't return 405 for methods that don't exist
    # against a colon-suffix path (there's no other verb registered
    # on the same template), so schemathesis's
    # ``UnsupportedMethodResponse`` check is fundamentally
    # inapplicable. Skip every operation whose path template contains
    # a colon.
    if ":" in path:
        return True
    # Proxy catch-alls surface as ``/v1/<prefix>/{path}`` in OpenAPI.
    # Match on the concrete prefix so we do not fuzz a route whose real
    # handler lives on another service.
    return any(path.startswith(prefix) for prefix in _PROXY_PREFIXES)


# Some operations do *semantic* validation that JSON Schema can't
# express, and legitimately answer 400 to schema-valid inputs. The
# Schemathesis ``positive_data_acceptance`` check whitelists
# 2xx / 401 / 403 / 404 / 409 / 5xx for "the schema said this should
# work", which is a fine default but wrong here — there is no schema
# in which arbitrary bytes are valid Rego. We surgically drop that one
# check for those routes; every other invariant (response schema,
# declared status codes, content-type, no-5xx) still runs.
from schemathesis.checks import (  # noqa: E402
    not_a_server_error,
)
from schemathesis.specs.openapi.checks import (  # noqa: E402
    positive_data_acceptance,
)

# Phase C: routes that legitimately answer 5xx (503 / 502 / 504) when
# an upstream service is not configured or unreachable. Schemathesis's
# ``not_a_server_error`` check treats any 5xx as a bug; we opt these
# gateway routes out because the 5xx *is* the correct answer.
_UPSTREAM_PROXY_OPERATIONS = frozenset(
    {
        ("GET", "/v1/alerts"),
        ("GET", "/v1/alerts/active"),
        ("GET", "/v1/alerts/{fingerprint}"),
        ("GET", "/v1/traces"),
        ("GET", "/v1/traces/{trace_id}"),
        ("GET", "/v1/secret-refs/{ref_id}/rotation"),
    }
)

_SEMANTIC_VALIDATION_OPERATIONS = frozenset(
    {
        # (method, path) — endpoints where a 400 on schema-valid input
        # is a *correct* answer (payload is syntactically valid JSON
        # but semantically malformed, e.g. Rego source text).
        ("PUT", "/v1/policies/bundles/{name}"),
        # Phase C: query parameters with pydantic-level pattern /
        # datetime constraints legitimately answer 422 when
        # schemathesis drafts the literal string "null". The
        # OpenAPI-derived schema doesn't capture pydantic's
        # per-field regex the way ``x-cf-*`` would, so
        # ``positive_data_acceptance`` incorrectly labels the
        # request "schema-valid".
        ("GET", "/v1/search"),
        ("GET", "/v1/mcp/invocations"),
        ("GET", "/v1/dlp/findings"),
        # Phase C: DLP profile create/upsert runs a semantic
        # ``actions`` validator that rejects schema-valid keys not
        # matching the ``DataClass`` naming rule. 400 is the correct
        # answer to ``{"actions": {"x-schemathesis-additional": ""}}``.
        ("POST", "/v1/dlp/policies"),
        ("PUT", "/v1/dlp/policies/{name}"),
        # Phase C: findings body has ``hits_count: int`` in strict mode
        # so ``false`` / ``123.0`` don't slip past. OpenAPI's ``integer``
        # is looser (whole-number floats count), so schemathesis
        # legitimately generates ``999999.0`` and we legitimately
        # reject it with 422.
        ("POST", "/v1/dlp/findings"),
        # Phase D: residency create/upsert runs semantic validators
        # (``_validate_regions``, ``_validate_scope``) that legitimately
        # 400 schema-valid input (uppercase region names, capability
        # without package). Same shape as the DLP profile pair above.
        ("POST", "/v1/residency/rules"),
        ("PUT", "/v1/residency/rules/{rule_id}"),
        # Phase D: lineage query rejects ``dataset`` without a ``:``
        # (400 in ``_parse_dataset_arg``) and the pydantic ``DatasetRef``
        # is strict about the ``name`` pattern -- schemathesis drafts
        # values that legitimately 400/422.
        ("GET", "/v1/lineage"),
        ("GET", "/v1/lineage/dataset/{namespace}/{name}"),
        ("POST", "/v1/lineage/events"),
        # Phase D: quarantine list has regex-constrained ``source`` and
        # ``state`` query params -- schemathesis drafts the literal
        # string ``"null"`` which correctly fails the pattern.
        ("GET", "/v1/quarantine"),
        # Write-through credentials: ``values`` is an open string map in
        # the schema, so ``{"": ""}`` is schema-valid -- but an empty
        # field name can't address a ``vault://…#fragment`` and an empty
        # value isn't a credential. 400 is the correct answer.
        ("POST", "/v1/secrets/material"),
            }
        )


def _excluded_checks_for(case: Any) -> list[Any]:
    method = (case.method or "").upper()
    path = case.path or ""
    excluded: list[Any] = []
    if (method, path) in _SEMANTIC_VALIDATION_OPERATIONS:
        excluded.append(positive_data_acceptance)
    if (method, path) in _UPSTREAM_PROXY_OPERATIONS:
        excluded.append(not_a_server_error)
    return excluded


# ---------------------------------------------------------------------------
# Hypothesis profile \u2014 tuned for CI vs local `pytest -x` runs.
# ---------------------------------------------------------------------------

CONTRACT_SETTINGS = settings(
    max_examples=25,
    # ASGI dispatch inside pytest can be spiky; a contract test isn't
    # a latency benchmark.
    deadline=None,
    suppress_health_check=[
        HealthCheck.too_slow,
        HealthCheck.filter_too_much,
        HealthCheck.data_too_large,
    ],
    # Skip the shrink phase \u2014 a contract failure with an arbitrary
    # counter-example is already actionable; shrinking multiplies CI time.
    phases=[Phase.explicit, Phase.reuse, Phase.generate],
)


# ---------------------------------------------------------------------------
# The actual property test.
# ---------------------------------------------------------------------------


@schema.parametrize()
@CONTRACT_SETTINGS
def test_openapi_contract(case: Any) -> None:
    """Fuzz every operation and check its response against the schema.

    Each generated ``case`` is a request derived from an operation's
    declared parameters, body, and content-types. ``call_and_validate``
    dispatches it through the ASGI transport and runs the full
    Schemathesis check bank against the response.
    """

    if _is_excluded(case):
        pytest.skip(
            f"operation excluded from generic contract fuzz: {case.method} {case.path}"
        )

    # Inject a plausible principal on every request \u2014 mutating routes
    # write an audit row keyed by this header. Without it the record
    # simply reads "anonymous" (already covered by test_api).
    case.headers = {
        **(case.headers or {}),
        "X-CF-Principal": f"contract-{uuid.uuid4()}",
    }

    # `call_and_validate` runs the request through the ASGI app AND
    # asserts:
    #   - status code appears in `responses`
    #   - response Content-Type matches the declared one
    #   - response body validates against the response schema
    #   - no 5xx on schema-conformant inputs
    case.call_and_validate(excluded_checks=_excluded_checks_for(case))