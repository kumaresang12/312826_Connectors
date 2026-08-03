"""Minimal JSON-RPC 2.0 envelope models.

Deliberately hand-rolled instead of pulling in an RPC library: MCP's
subset is tiny, and this file is the *only* place the wire types live
so keeping them explicit is worth more than a dependency.
"""

from __future__ import annotations

from enum import IntEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class JSONRPCErrorCode(IntEnum):
    """Standard JSON-RPC 2.0 error codes.

    MCP inherits them verbatim and reserves the -32000..-32099 range for
    implementation-defined server errors; we use:

    - ``-32001 TOOL_DISPATCH_FAILED`` for downstream dispatch failures.
    - ``-32002 CAPABILITY_NOT_EXPOSED`` for tools not in the tenant's catalog.
    - ``-32003 UNAUTHORIZED`` (Phase 8) for a failed OAuth 2.1 check.
    - ``-32004 FORBIDDEN`` (Phase 8) for a verified token that lacks the
      required capability scope.
    """

    PARSE_ERROR = -32700
    INVALID_REQUEST = -32600
    METHOD_NOT_FOUND = -32601
    INVALID_PARAMS = -32602
    INTERNAL_ERROR = -32603
    # Implementation-defined:
    TOOL_DISPATCH_FAILED = -32001
    CAPABILITY_NOT_EXPOSED = -32002
    UNAUTHORIZED = -32003
    FORBIDDEN = -32004


class JSONRPCRequest(BaseModel):
    """Incoming JSON-RPC 2.0 request.

    Notifications (no ``id`` field) are legal per the spec but MCP itself
    treats every method that mutates state as a request-response, so we
    keep ``id`` optional here and reflect it back verbatim (or ``null``).
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    jsonrpc: str = Field(..., pattern=r"^2\.0$")
    method: str = Field(..., min_length=1, max_length=200)
    params: dict[str, Any] | list[Any] | None = None
    id: str | int | None = None


class JSONRPCError(BaseModel):
    """Structured error object returned inside a JSONRPCResponse."""

    model_config = ConfigDict(extra="forbid")

    code: int
    message: str
    data: Any | None = None


class JSONRPCResponse(BaseModel):
    """One response — carries exactly one of ``result`` or ``error``."""

    model_config = ConfigDict(extra="forbid")

    jsonrpc: str = Field(default="2.0", pattern=r"^2\.0$")
    id: str | int | None = None
    result: Any | None = None
    error: JSONRPCError | None = None

    @classmethod
    def ok(cls, *, id: str | int | None, result: Any) -> "JSONRPCResponse":
        return cls(id=id, result=result, error=None)

    @classmethod
    def err(
        cls,
        *,
        id: str | int | None,
        code: JSONRPCErrorCode | int,
        message: str,
        data: Any | None = None,
    ) -> "JSONRPCResponse":
        return cls(
            id=id,
            result=None,
            error=JSONRPCError(
                code=int(code),
                message=message,
                data=data,
            ),
        )


__all__ = [
    "JSONRPCError",
    "JSONRPCErrorCode",
    "JSONRPCRequest",
    "JSONRPCResponse",
]
