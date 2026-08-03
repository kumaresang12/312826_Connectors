"""ASGI middleware that runs :func:`cf_dlp.scan_payload` over JSON
responses on their way out.

Design
------
* Applies only to responses whose ``Content-Type`` starts with
  ``application/json`` -- binary / streaming responses are passed
  through unchanged. This matches the deliberate scope of Phase 12:
  tool outputs and REST bodies. Binary uploads / downloads are out
  of scope and DLP-scanned at ingestion time (see
  :func:`cf_dlp.scan_record`).
* Extracts every string value from the parsed JSON, joins with
  ``"\n"``, and passes the joined text to :func:`scan_payload`.
* On ``ACTION == REDACT``, rewrites the JSON with each hit's
  replacement substituted in *every* string value that contains it,
  preserving structure.
* On ``ACTION == REFUSE``, replaces the response with HTTP 403 and
  a machine-readable ``{"detail": ..., "dlp_reason": ...}`` body.
* Tenants come from the ``X-CF-Tenant`` header when the app has not
  wired a smarter resolver.

The middleware is intentionally header-driven -- it stays
independent of any given service's auth layer. Callers that already
have a per-request principal wire ``tenant_from_request`` to a
resolver that reads it off ``request.state`` etc.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from cf_dlp.models import Action, ScanHit
from cf_dlp.profiles import DlpProfile
from cf_dlp.scan import scan_payload
from cf_dlp.scanners import Scanner


TenantResolver = Callable[[Mapping[bytes, bytes]], str | None]


def _default_tenant_resolver(headers: Mapping[bytes, bytes]) -> str | None:
    raw = headers.get(b"x-cf-tenant")
    if raw is None:
        return None
    try:
        return raw.decode("ascii")
    except UnicodeDecodeError:
        return None


def _iter_strings(node: Any) -> list[str]:
    """Depth-first collect every string value in a JSON tree."""
    out: list[str] = []

    def walk(n: Any) -> None:
        if isinstance(n, str):
            out.append(n)
        elif isinstance(n, dict):
            for v in n.values():
                walk(v)
        elif isinstance(n, list):
            for v in n:
                walk(v)

    walk(node)
    return out


def _rewrite_strings(node: Any, hits: tuple[ScanHit, ...]) -> Any:
    """Walk a JSON tree replacing every rule's match with its
    replacement.

    We rewrite per-value using ``str.replace(match_text, replacement)``
    where ``match_text`` comes from the original joined text via the
    hit's span. Overlapping hits are handled by :func:`redact` at the
    ``scan_payload`` layer for the *joined* view; this layer performs
    a best-effort per-value substitution using the same replacements
    so downstream JSON consumers still see the redacted values.
    """
    if not hits:
        return node
    replacements: list[tuple[str, str]] = []
    # Deduplicate to avoid re-replacing identical spans.
    seen: set[tuple[str, str]] = set()
    for hit in hits:
        # We don't have the original substring here, but the sample
        # is a masked excerpt -- so instead we key off the
        # replacement string alone by re-scanning each value with the
        # same scanner in the caller. For robustness we take the
        # simpler path: recall that scan_payload already returns the
        # fully-redacted joined text; middleware uses that when
        # feasible. Fall back to per-value scan below.
        _ = hit  # placeholder to keep type-checkers happy.
    return node  # replaced by the per-value scan strategy in scan_response.


class DlpMiddleware:
    """ASGI middleware that scans + rewrites JSON response bodies.

    Wire it in via :func:`install_dlp_middleware` rather than adding
    it to the ASGI stack directly -- the helper handles the tricky
    ordering (must run *after* the app so the body is available and
    *before* the response is sent).
    """

    def __init__(
        self,
        app: Callable[..., Awaitable[None]],
        *,
        scanner: Scanner,
        profile_for: Callable[[str | None], DlpProfile],
        tenant_from_headers: TenantResolver = _default_tenant_resolver,
        content_type_prefix: str = "application/json",
        counters: Mapping[str, Any] | None = None,
    ) -> None:
        self._app = app
        self._scanner = scanner
        self._profile_for = profile_for
        self._tenant_from_headers = tenant_from_headers
        self._prefix = content_type_prefix
        self._counters = counters or {}

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Callable[[], Awaitable[dict[str, Any]]],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        if scope.get("type") != "http":
            await self._app(scope, receive, send)
            return

        # Buffer everything the app sends so we can inspect and
        # rewrite the body before flushing to the client.
        started: dict[str, Any] = {}
        body_chunks: list[bytes] = []

        async def buffer_send(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                started.update(message)
            elif message["type"] == "http.response.body":
                body_chunks.append(message.get("body", b""))
                if not message.get("more_body"):
                    await self._flush(scope, started, body_chunks, send)

        await self._app(scope, receive, buffer_send)

    async def _flush(
        self,
        scope: dict[str, Any],
        started: dict[str, Any],
        body_chunks: list[bytes],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        headers: list[tuple[bytes, bytes]] = list(started.get("headers", []))
        header_map = {k.lower(): v for k, v in headers}
        content_type = header_map.get(b"content-type", b"").decode("latin-1")
        raw_body = b"".join(body_chunks)

        if not content_type.startswith(self._prefix) or not raw_body:
            await send(started)
            await send({"type": "http.response.body", "body": raw_body})
            return

        # Only touch responses we can safely decode.
        try:
            payload: Any = json.loads(raw_body)
        except json.JSONDecodeError:
            await send(started)
            await send({"type": "http.response.body", "body": raw_body})
            return

        # Collect all string values, scan the joined view.
        request_headers: dict[bytes, bytes] = {
            k.lower(): v for k, v in scope.get("headers", ())
        }
        tenant = self._tenant_from_headers(request_headers)
        profile = self._profile_for(tenant)

        strings = _iter_strings(payload)
        if not strings:
            await send(started)
            await send({"type": "http.response.body", "body": raw_body})
            return

        joined = "\n".join(strings)
        verdict = scan_payload(
            joined, profile=profile, scanner=self._scanner
        )

        if verdict.action == Action.ALLOW:
            self._count(
                "scans", tenant=tenant, action="allow", profile=profile.name
            )
            await send(started)
            await send({"type": "http.response.body", "body": raw_body})
            return

        if verdict.action == Action.REFUSE:
            self._count(
                "scans", tenant=tenant, action="refuse", profile=profile.name
            )
            self._count("refusals", tenant=tenant, profile=profile.name)
            new_body = json.dumps(
                {
                    "detail": "response refused by DLP policy",
                    "dlp_reason": verdict.reason,
                }
            ).encode("utf-8")
            new_headers = [
                (k, v)
                for k, v in headers
                if k.lower() not in (b"content-length", b"content-type")
            ]
            new_headers.append((b"content-type", b"application/json"))
            new_headers.append(
                (b"content-length", str(len(new_body)).encode("ascii"))
            )
            await send(
                {
                    "type": "http.response.start",
                    "status": 403,
                    "headers": new_headers,
                }
            )
            await send({"type": "http.response.body", "body": new_body})
            return

        # REDACT: rewrite every string in the JSON tree by scanning it
        # in isolation and applying its own redaction.
        rewritten = _rewrite_json(payload, self._scanner, profile)
        new_body = json.dumps(rewritten).encode("utf-8")
        new_headers = [
            (k, v)
            for k, v in headers
            if k.lower() != b"content-length"
        ]
        new_headers.append(
            (b"content-length", str(len(new_body)).encode("ascii"))
        )
        self._count(
            "scans", tenant=tenant, action="redact", profile=profile.name
        )
        for dc in verdict.data_classes:
            self._count("hits", tenant=tenant, data_class=dc.value)
        await send(
            {
                "type": "http.response.start",
                "status": started.get("status", 200),
                "headers": new_headers,
            }
        )
        await send({"type": "http.response.body", "body": new_body})

    def _count(self, name: str, **labels: str) -> None:
        counter = self._counters.get(name)
        if counter is None:
            return
        try:
            counter.labels(
                **{k: (v or "unknown") for k, v in labels.items()}
            ).inc()
        except Exception:  # pragma: no cover - defensive
            return


def _rewrite_json(node: Any, scanner: Scanner, profile: DlpProfile) -> Any:
    """Return a copy of the JSON tree with every string value scanned
    and its redacted form substituted."""

    if isinstance(node, str):
        verdict = scan_payload(node, profile=profile, scanner=scanner)
        if verdict.action == Action.ALLOW:
            return node
        # For REFUSE at value level we still redact -- the outer
        # middleware has already picked REFUSE at the *joined* view
        # only if the profile refuses on those data classes. Here we
        # only reach this path on REDACT-at-joined, so REFUSE-at-value
        # is impossible unless the profile mismatches; safest fallback
        # is a bare "[REDACTED]".
        if verdict.action == Action.REFUSE:
            return "[REDACTED]"
        return verdict.redacted
    if isinstance(node, dict):
        return {k: _rewrite_json(v, scanner, profile) for k, v in node.items()}
    if isinstance(node, list):
        return [_rewrite_json(v, scanner, profile) for v in node]
    return node


def install_dlp_middleware(
    app: Any,
    *,
    scanner: Scanner,
    profile_for: Callable[[str | None], DlpProfile],
    tenant_from_headers: TenantResolver = _default_tenant_resolver,
    counters: Mapping[str, Any] | None = None,
) -> None:
    """Wire :class:`DlpMiddleware` into a FastAPI / Starlette app."""

    app.add_middleware(
        DlpMiddleware,
        scanner=scanner,
        profile_for=profile_for,
        tenant_from_headers=tenant_from_headers,
        counters=counters,
    )


__all__ = [
    "DlpMiddleware",
    "TenantResolver",
    "install_dlp_middleware",
]
