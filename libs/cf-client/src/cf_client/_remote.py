"""Remote execution: dispatch to the control plane and collect the run's records.

Flow (matches the console's own ``:execute`` path):

1. ``POST /v1/connectors/{id}:execute`` returns a ``run_id`` (status starts
   ``pending``).
2. Poll ``GET /v1/runs/{run_id}`` until the run reaches a terminal state.
3. On ``succeeded`` return the collected ``records``; otherwise raise
   :class:`CfExecutionError` carrying the run's error trail.

Secrets never leave the platform in this mode — the runtime worker resolves
``vault://`` refs and broker-mints downstream credentials.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx

from cf_client._catalog import ConnectionInfo
from cf_client._http import raise_for_status
from cf_client.errors import CfExecutionError
from cf_client.result import ExecResult

#: Run states that end polling (identical to the control plane's runs router).
TERMINAL_STATES = frozenset({"succeeded", "failed", "cancelled"})
_SUCCESS = "succeeded"


async def execute_remote(
    http: httpx.AsyncClient,
    info: ConnectionInfo,
    capability: str,
    input: dict[str, Any] | None,
    *,
    idempotency_key: str | None = None,
    poll_interval: float = 1.0,
    timeout: float = 120.0,
) -> ExecResult:
    """Execute ``capability`` against ``info`` and wait for the run's records."""
    resp = await http.post(
        f"/v1/connectors/{info.id}:execute",
        json={
            "capability": capability,
            "input": input or {},
            "idempotency_key": idempotency_key or "",
        },
    )
    raise_for_status(resp)
    dispatched = resp.json()
    run_id = str(dispatched.get("run_id", ""))
    status = str(dispatched.get("status") or "pending")

    run: dict[str, Any] = dispatched
    deadline = time.monotonic() + timeout
    while status not in TERMINAL_STATES:
        if time.monotonic() > deadline:
            raise CfExecutionError(
                f"run {run_id!r} did not reach a terminal state within "
                f"{timeout:g}s (last status {status!r})",
                status=status,
                run_id=run_id,
            )
        await asyncio.sleep(poll_interval)
        poll = await http.get(f"/v1/runs/{run_id}")
        raise_for_status(poll)
        run = poll.json()
        status = str(run.get("status") or status)

    records = list(run.get("records") or [])
    if status != _SUCCESS:
        raise CfExecutionError(
            f"run {run_id!r} finished with status {status!r}",
            status=status,
            run_id=run_id,
            records=records,
            error_type=_opt_str(run.get("error_type")),
            error_message=_opt_str(run.get("error_message")),
        )
    return ExecResult(status=status, records=records, run_id=run_id)


def _opt_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


__all__ = ["TERMINAL_STATES", "execute_remote"]
