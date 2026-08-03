"""Unit tests for :mod:`cf_http.problem`.

We prove four properties:

1. A raised ``HTTPException`` with a string ``detail`` becomes a
   ``ProblemDetail`` with the reason-phrase as ``title`` and the raw
   string as ``detail``.
2. A raised ``HTTPException`` with a structured ``detail`` preserves the
   payload under ``extra['errors']`` and stringifies ``detail``.
3. Response headers on the raised exception (e.g. ``Retry-After``) are
   forwarded on the rewritten response.
4. The RFC 7807 media-type constant is exported so routes that want it
   can opt in without duplicating the string.

The handler itself emits ``application/json`` (the framework-wide
default) to match what every shipped OpenAPI schema declares for error
branches; ``application/problem+json`` is exposed as
:data:`cf_http.PROBLEM_MEDIA_TYPE` for callers that explicitly want it.
"""

from __future__ import annotations

from cf_http import PROBLEM_MEDIA_TYPE, install_problem_detail_handler
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient


def _build_app() -> FastAPI:
    app = FastAPI()

    @app.get("/plain")
    def plain() -> dict[str, str]:
        raise HTTPException(status_code=404, detail="who dis")

    @app.get("/structured")
    def structured() -> dict[str, str]:
        raise HTTPException(status_code=400, detail={"field": "name", "why": "empty"})

    @app.get("/rate-limited")
    def rate_limited() -> dict[str, str]:
        raise HTTPException(
            status_code=429,
            detail="calm down",
            headers={"Retry-After": "7"},
        )

    install_problem_detail_handler(app)
    return app


def test_string_detail_is_preserved_verbatim() -> None:
    client = TestClient(_build_app())
    r = client.get("/plain")
    assert r.status_code == 404
    assert r.headers["content-type"].startswith("application/json")
    body = r.json()
    assert body == {"title": "Not Found", "detail": "who dis", "code": None, "extra": {}}


def test_structured_detail_is_stashed_under_extra_errors() -> None:
    client = TestClient(_build_app())
    r = client.get("/structured")
    assert r.status_code == 400
    body = r.json()
    assert body["title"] == "Bad Request"
    assert body["extra"] == {"errors": {"field": "name", "why": "empty"}}
    assert isinstance(body["detail"], str)
    assert "name" in body["detail"]


def test_exception_headers_are_forwarded() -> None:
    client = TestClient(_build_app())
    r = client.get("/rate-limited")
    assert r.status_code == 429
    assert r.headers.get("retry-after") == "7"
    body = r.json()
    assert body["title"] == "Too Many Requests"
    assert body["detail"] == "calm down"


def test_media_type_constant_is_exported() -> None:
    """The RFC 7807 media type is exposed for routes that want it verbatim."""
    assert PROBLEM_MEDIA_TYPE == "application/problem+json"


def test_handler_registration_is_idempotent() -> None:
    """Registering twice must not raise; the last registration wins."""
    app = FastAPI()
    install_problem_detail_handler(app)
    install_problem_detail_handler(app)

    @app.get("/x")
    def x() -> None:
        raise HTTPException(status_code=418, detail="teapot")

    r = TestClient(app).get("/x")
    assert r.status_code == 418
    assert r.json()["detail"] == "teapot"
