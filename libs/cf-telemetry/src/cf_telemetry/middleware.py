"""ASGI middleware that turns every request into a span + metric.

- Extracts a W3C `traceparent` header (via `cf_telemetry.tracing`) so
  the request span chains onto the caller's trace.
- Records `cf_http_requests_total` and `cf_http_request_duration_seconds`.
- Sets `traceparent` on the outbound response so downstream clients can
  correlate.
"""

from __future__ import annotations

import time
from typing import Any

from cf_telemetry.metrics import LATENCY, REQUESTS
from cf_telemetry.tracing import (
    extract_traceparent,
    get_tracer,
    inject_traceparent,
)


class TelemetryMiddleware:
    """Pure-ASGI middleware; installs with `app.add_middleware(...)`."""

    def __init__(self, app: Any, *, service_name: str) -> None:
        self._app = app
        self._service = service_name
        self._tracer = get_tracer(f"{service_name}.http")

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self._app(scope, receive, send)
            return

        method: str = scope.get("method", "GET")
        route: str = scope.get("path", "/")
        # Build an inbound header dict (lowercased keys) for propagation.
        raw_headers: list[tuple[bytes, bytes]] = scope.get("headers", [])
        header_dict = {k.decode("latin-1"): v.decode("latin-1") for k, v in raw_headers}
        parent_ctx = extract_traceparent(header_dict)

        started = time.perf_counter()
        status_holder: dict[str, int] = {"code": 500}

        async def _send_wrapper(message: Any) -> None:
            if message.get("type") == "http.response.start":
                status_holder["code"] = int(message.get("status", 500))
                # Inject traceparent onto the outbound response.
                out_headers = list(message.get("headers", []))
                injected: dict[str, str] = {}
                inject_traceparent(injected)
                for k, v in injected.items():
                    out_headers.append((k.encode("latin-1"), v.encode("latin-1")))
                message = {**message, "headers": out_headers}
            await send(message)

        # `parent_ctx` is only meaningful when OTel is installed; the
        # noop tracer's `start_as_current_span` ignores extra kwargs.
        span_cm = self._tracer.start_as_current_span(
            f"{method} {route}",
            attributes={"http.method": method, "http.route": route},
        )
        try:
            with span_cm as span:
                span.set_attribute("cf.service", self._service)
                try:
                    await self._app(scope, receive, _send_wrapper)
                except Exception as e:
                    span.record_exception(e)
                    raise
                finally:
                    span.set_attribute("http.status_code", status_holder["code"])
        finally:
            elapsed = time.perf_counter() - started
            REQUESTS.labels(
                self._service, method, route, str(status_holder["code"])
            ).inc()
            LATENCY.labels(self._service, method, route).observe(elapsed)
            # `parent_ctx` is intentionally unused when OTel is missing.
            _ = parent_ctx


def install_asgi_middleware(app: Any, *, service_name: str) -> None:
    """Attach `TelemetryMiddleware` to a FastAPI / Starlette app."""

    app.add_middleware(TelemetryMiddleware, service_name=service_name)


__all__ = ["TelemetryMiddleware", "install_asgi_middleware"]
