"""RFC 7807-ish ``ProblemDetail`` DTO and the global handler that produces it.

Notes on shape
--------------

* ``title`` is the canonical HTTP reason-phrase for the status code
  (e.g. "Not Found", "Conflict"). Static per status.
* ``detail`` must be a **string**. When a route raises
  ``HTTPException`` with a structured ``detail`` (say,
  ``ValidationError.errors()``), the handler stringifies it into
  ``detail`` and preserves the original under ``extra["errors"]`` so
  callers that want the structured form can still get it.
* ``code`` is an optional machine-readable slug. Individual routes set
  it directly when they build a response themselves; the generic
  handler leaves it ``None``.
* ``exc.headers`` (e.g. ``WWW-Authenticate``, ``Retry-After``) are
  preserved on the response so 401 / 429 semantics stay intact.
* ``RequestValidationError`` (HTTP 422) is **not** rewritten by this
  handler: FastAPI already declares the 422 branch as
  ``HTTPValidationError`` in its OpenAPI, and forcing a
  ``ProblemDetail`` there would break the schema instead of aligning
  with it. Services that want a unified 422 shape must convert
  explicitly at the route level.

The media type is ``application/problem+json``. It is available on this
module as :data:`PROBLEM_MEDIA_TYPE`.
"""

from __future__ import annotations

from http import HTTPStatus
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse

if TYPE_CHECKING:  # pragma: no cover - import cycle avoidance
    from fastapi import FastAPI


PROBLEM_MEDIA_TYPE = "application/problem+json"


class ProblemDetail(BaseModel):
    """RFC 7807-ish error body used for non-2xx responses.

    Every field except ``title`` and ``detail`` is optional so routes
    can start minimal and grow the shape without breaking clients.
    """

    title: str
    detail: str
    code: str | None = None
    extra: dict[str, object] = Field(default_factory=dict)


def _problem_from_exception(exc: StarletteHTTPException) -> ProblemDetail:
    """Build a :class:`ProblemDetail` for a raised ``HTTPException``.

    Split out so tests can drive it without booting a FastAPI app.
    """

    try:
        title = HTTPStatus(exc.status_code).phrase
    except ValueError:  # pragma: no cover - non-standard status codes
        title = "HTTP Error"

    raw = exc.detail
    extra: dict[str, object] = {}
    if isinstance(raw, str):
        detail = raw
    elif raw is None:
        detail = title
    else:
        # Preserve the structured payload; give clients a stable string too.
        extra["errors"] = raw
        detail = str(raw)

    return ProblemDetail(title=title, detail=detail, extra=extra)


async def http_exception_to_problem_detail(
    request: Request,
    exc: StarletteHTTPException,
) -> JSONResponse:
    """Starlette exception handler: rewrite ``HTTPException`` as a ``ProblemDetail``.

    Registered by :func:`install_problem_detail_handler`. Preserves
    ``exc.headers`` so ``Retry-After`` / ``WWW-Authenticate`` etc.
    survive the rewrite.
    """

    problem = _problem_from_exception(exc)
    return JSONResponse(
        status_code=exc.status_code,
        content=problem.model_dump(mode="json"),
        headers=getattr(exc, "headers", None),
    )

def install_problem_detail_handler(app: FastAPI) -> None:
    """Register the ProblemDetail-shaped ``HTTPException`` handler on ``app``.

    Registered against :class:`starlette.exceptions.HTTPException` (the
    base that :class:`fastapi.HTTPException` inherits from), so both
    flavours are covered by one registration.

    Safe to call more than once — subsequent calls simply overwrite the
    previous registration with an identical handler.
    """

    app.add_exception_handler(StarletteHTTPException, http_exception_to_problem_detail)


def _extra_response_types() -> dict[str, Any]:
    """OpenAPI ``responses`` fragment describing a ProblemDetail body.

    Convenience helper: services and routers can pass this to FastAPI's
    ``responses=`` kwarg on individual routes so the schema advertises
    the ProblemDetail shape for their error status codes.
    """

    return {"model": ProblemDetail, "description": "Error response (RFC 7807)"}


__all__ = [
    "PROBLEM_MEDIA_TYPE",
    "ProblemDetail",
    "http_exception_to_problem_detail",
    "install_problem_detail_handler",
]