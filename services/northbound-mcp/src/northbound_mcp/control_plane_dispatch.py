"""A production ``Dispatcher`` that bridges MCP ``tools/call`` to the runtime.

The in-memory dispatcher only echoes input; this one actually runs the
connector. Rather than re-implement the scheduler/Kafka wiring, it reuses
the path the console already exercises:

    MCP tools/call
      -> control-plane  POST /v1/connectors/{id}:execute
        -> northbound-rest -> scheduler -> Kafka -> runtime-worker
      <- worker publishes cf.results.* -> control-plane results consumer
         updates the RunRecord (status + records)
    MCP polls  GET /v1/runs/{run_id}  until terminal, returns the records.

Why control-plane and not northbound-rest directly: northbound-rest's own
in-memory run registry is never fed back from ``cf.results.*`` (a known
gap), so its ``GET /v1/runs/{id}`` stays ``pending`` with no records. The
control-plane run store *is* updated by the results consumer, so it's the
only place records are observable over HTTP.

Exposure stays a strict whitelist: the dispatcher only knows how to run a
``(tenant, connector)`` pair that the operator mapped to a concrete
connection name. Anything else returns a failed ``DispatchResult`` (which
the MCP layer turns into a ``TOOL_DISPATCH_FAILED`` JSON-RPC error).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
from runtime_worker import RunRequest

from northbound_mcp.dispatch import DispatchResult

_TERMINAL = frozenset({"succeeded", "failed", "cancelled"})


@dataclass(slots=True)
class ControlPlaneBridgeDispatcher:
    """Dispatch MCP tool calls through the control-plane ``:execute`` path.

    Parameters
    ----------
    base_url:
        Control-plane base URL, e.g. ``http://control-plane-api:8080``.
    connection_names:
        Whitelist map ``(tenant, connector) -> connection name``. The
        connection must already exist (registered via the console/API);
        its stored config + secret refs are what the runtime resolves.
    poll_interval_seconds / timeout_seconds:
        How often and how long to poll ``GET /v1/runs/{id}`` for a
        terminal status before giving up.
    client_factory:
        Optional factory returning an ``httpx.AsyncClient`` — injected by
        tests with a ``MockTransport``. Defaults to a plain client.
    """

    base_url: str
    connection_names: dict[tuple[str, str], str] = field(default_factory=dict)
    poll_interval_seconds: float = 0.5
    timeout_seconds: float = 60.0
    client_factory: Callable[[], httpx.AsyncClient] | None = None
    #: Bearer token presented to a Keycloak-mode control plane. Empty ⇒
    #: rely on ``x-cf-principal`` header trust (dev mode).
    control_token: str = ""

    def _client(self) -> httpx.AsyncClient:
        if self.client_factory is not None:
            return self.client_factory()
        return httpx.AsyncClient(base_url=self.base_url, timeout=10.0)

    def _headers(self, principal: str, *, json_body: bool = False) -> dict[str, str]:
        """Headers for a control-plane call.

        Always sends ``x-cf-principal`` (drives the ``mcp.tool.invoked``
        audit). Adds ``Authorization: Bearer`` when a service token is
        configured so a Keycloak-mode control plane accepts the call
        instead of rejecting header-trust with a 401.
        """
        headers = {"x-cf-principal": principal}
        if json_body:
            headers["content-type"] = "application/json"
        if self.control_token.strip():
            headers["Authorization"] = f"Bearer {self.control_token.strip()}"
        return headers

    async def dispatch(self, request: RunRequest) -> DispatchResult:
        # Whitelist-first (§5.4): the connector must be MCP-exposed for this
        # tenant at all. The map value is a connection name, or a comma-list
        # of names when >1 connection is exposed (§4.2 CF_MCP_*_CONNECTIONS).
        exposed_spec = self.connection_names.get((request.tenant, request.connector))
        if not exposed_spec:
            return DispatchResult(
                ok=False,
                run_id=request.run_id,
                error_type="CapabilityNotExposed",
                error_message=(
                    f"no connection mapped for tenant={request.tenant!r} "
                    f"connector={request.connector!r}"
                ),
            )
        exposed_names = [n.strip() for n in exposed_spec.split(",") if n.strip()]

        # A principal that encodes the tool so the control-plane can emit
        # an ``mcp.tool.invoked`` audit row (surfaced on the console's MCP
        # Invocations tab).
        principal = f"spiffe://mcp/{request.connector}/{request.capability}"

        # Connection Handle (§2.3): the `connection` arg is *routing* metadata,
        # not connector input. Strip it before forwarding to `:execute`.
        connection_arg = request.input.get("connection")
        forward_input = {k: v for k, v in request.input.items() if k != "connection"}

        async with self._client() as client:
            # Instances are fetched scoped to (tenant, connector), so a handle
            # from another tenant simply never appears here — tenant binding
            # (§5.1) is enforced by the query, not by parsing the handle.
            instances = await self._list_instances(
                client, tenant=request.tenant, connector=request.connector,
                principal=principal,
            )
            if instances is None:
                return DispatchResult(
                    ok=False,
                    run_id=request.run_id,
                    error_type="ControlPlaneUnreachable",
                    error_message="could not list connections from control-plane",
                )

            target, err = self._select_instance(
                instances,
                request=request,
                connection_arg=connection_arg,
                exposed_names=exposed_names,
            )
            if err is not None:
                return err
            assert target is not None
            instance_id = str(target.get("id"))

            try:
                exec_resp = await client.post(
                    f"/v1/connectors/{instance_id}:execute",
                    headers=self._headers(principal, json_body=True),
                    json={
                        "capability": request.capability,
                        "input": forward_input,
                        "idempotency_key": request.idempotency_key,
                    },
                )
            except httpx.HTTPError as exc:  # pragma: no cover - network path
                return DispatchResult(
                    ok=False,
                    run_id=request.run_id,
                    error_type="ControlPlaneUnreachable",
                    error_message=str(exc),
                )
            if exec_resp.status_code != 200:
                return DispatchResult(
                    ok=False,
                    run_id=request.run_id,
                    error_type="ExecuteRejected",
                    error_message=f"control-plane :execute returned {exec_resp.status_code}",
                )

            run_id = str((exec_resp.json() or {}).get("run_id") or request.run_id)
            return await self._poll_run(client, run_id=run_id, principal=principal)

    def _select_instance(
        self,
        instances: list[dict[str, Any]],
        *,
        request: RunRequest,
        connection_arg: Any,
        exposed_names: list[str],
    ) -> tuple[dict[str, Any] | None, DispatchResult | None]:
        """Apply the §2.4 selection rules; return ``(instance, None)`` or
        ``(None, error)``.

        - ``connection`` arg present → resolve by handle **or** name (the
          name alias is dev ergonomics, §2.2) among the tenant's instances
          of this connector. Miss → ``ConnectionNotFound`` (never an
          existence oracle across tenants).
        - absent + exactly one exposed connection → use it (today's path).
        - absent + >1 exposed → ``ConnectionHandleRequired`` with the valid
          handles in the message.
        """
        by_name = {i["name"]: i for i in instances if i.get("name")}
        by_handle = {i["handle"]: i for i in instances if i.get("handle")}

        if connection_arg is not None:
            inst = by_handle.get(connection_arg) or by_name.get(connection_arg)
            if inst is None:
                return None, DispatchResult(
                    ok=False,
                    run_id=request.run_id,
                    error_type="ConnectionNotFound",
                    error_message=(
                        f"connection {connection_arg!r} not found for connector "
                        f"{request.connector!r}"
                    ),
                )
            return inst, None

        exposed = [by_name[n] for n in exposed_names if n in by_name]
        if not exposed:
            return None, DispatchResult(
                ok=False,
                run_id=request.run_id,
                error_type="ConnectionNotFound",
                error_message=(
                    f"exposed connection(s) {exposed_names!r} not found for "
                    f"connector {request.connector!r}"
                ),
            )
        if len(exposed) > 1:
            handles = ", ".join(
                f"{i.get('handle') or i.get('name')} ({i.get('name')})" for i in exposed
            )
            return None, DispatchResult(
                ok=False,
                run_id=request.run_id,
                error_type="ConnectionHandleRequired",
                error_message=(
                    "multiple connections are exposed for connector "
                    f"{request.connector!r}; pass a 'connection' handle. "
                    f"Valid handles: {handles}"
                ),
            )
        return exposed[0], None

    async def _list_instances(
        self,
        client: httpx.AsyncClient,
        *,
        tenant: str,
        connector: str,
        principal: str,
    ) -> list[dict[str, Any]] | None:
        """Return the tenant's connection instances for ``connector`` (each
        dict carries ``id``/``name``/``handle``), or ``None`` on error."""
        try:
            resp = await client.get(
                "/v1/connectors",
                params={"package_name": connector, "tenant_id": tenant},
                headers=self._headers(principal),
            )
        except httpx.HTTPError:  # pragma: no cover - network path
            return None
        if resp.status_code != 200:
            return None
        body = resp.json() or []
        return [i for i in body if isinstance(i, dict)]

    async def _poll_run(
        self, client: httpx.AsyncClient, *, run_id: str, principal: str
    ) -> DispatchResult:
        deadline = time.monotonic() + self.timeout_seconds
        while time.monotonic() < deadline:
            try:
                resp = await client.get(
                    f"/v1/runs/{run_id}", headers=self._headers(principal)
                )
            except httpx.HTTPError:  # pragma: no cover - network path
                await asyncio.sleep(self.poll_interval_seconds)
                continue
            if resp.status_code == 200:
                run = resp.json() or {}
                status = str(run.get("status", ""))
                if status in _TERMINAL:
                    records = tuple(run.get("records") or [])
                    return DispatchResult(
                        ok=status == "succeeded",
                        run_id=run_id,
                        records=records,
                        error_type=run.get("error_type"),
                        error_message=run.get("error_message"),
                    )
            await asyncio.sleep(self.poll_interval_seconds)
        return DispatchResult(
            ok=False,
            run_id=run_id,
            error_type="Timeout",
            error_message=f"run {run_id} did not reach a terminal status in time",
        )


__all__ = ["ControlPlaneBridgeDispatcher"]
