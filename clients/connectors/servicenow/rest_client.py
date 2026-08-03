#!/usr/bin/env python3
"""REST test client for the servicenow connector — with an explicit poll loop.

This is the "watch the polling happen" companion to ``mcp_client.py``.
An action dispatch is asynchronous: you POST to kick off a run, get a
``run_id`` back immediately, then poll ``GET /v1/runs/{run_id}`` until the
run reaches a terminal status and carries records.

Two modes (``--mode``)
----------------------
control-plane  (default, port 8080)
    The path the MCP bridge itself uses, and the ONLY place records are
    observable over HTTP today:

        GET  /v1/connectors?package_name=servicenow&tenant_id=<t>  (pick instance)
        POST /v1/connectors/{instance_id}:execute                  (start run)
        GET  /v1/runs/{run_id}                                      (poll <--)

northbound  (port 8081)
    The public REST connector surface. Same 202-then-poll shape, keyed by
    ``connection_id`` instead of instance id. NOTE: northbound-rest's own
    in-memory run registry is not fed from ``cf.results.*`` (a known gap),
    so its ``GET /v1/runs`` may stay ``pending`` with no records — use it
    to exercise the API shape, and control-plane mode to actually see data.

Usage
-----
    # list incidents (control-plane mode; auto-resolves the acme-eu instance,
    # then prints the poll loop pending -> ... -> succeeded):
    python3 clients/connectors/servicenow/rest_client.py --capability list_incidents

    # list change requests
    python rest_client.py --capability list_changes

    # get one record by sys_id
    python rest_client.py --capability get_record \
        --input sys_id=<sys_id> --input table=incident

    # target a specific instance / connection explicitly
    python rest_client.py --capability list_incidents --instance-id <uuid>

    # exercise the public REST surface instead
    python rest_client.py --mode northbound --connection-id acme-servicenow-dev \
        --capability list_incidents

Auth (local keycloak stack)
---------------------------
Brought up via ``deploy/local/up.sh`` the control plane runs in
``keycloak`` auth_mode, so calls need a bearer token. This client mints
one (password grant, user ``acme-user`` → ``cf_tenant=acme-eu``) unless
you pass ``--token`` or ``--no-login``. ``acme-eu`` is the tenant the demo
servicenow connection (``acme-servicenow-dev``) lives under.

Env knobs (overridable by flags):
    CONTROL_PLANE_URL   default http://localhost:8080
    NORTHBOUND_REST_URL default http://localhost:8081
    CF_TENANT           default acme-eu (overridden by the token's cf_tenant)
    CF_PRINCIPAL        default spiffe://local/servicenow-rest-client
    CF_CONTROL_TOKEN    pre-minted bearer; skips auto-login when set
    KC_URL              default http://localhost:8380  (Keycloak base)
    KC_REALM/KC_CLIENT/KC_SECRET/KC_USER/KC_PASS  password-grant inputs
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import time
import uuid
from typing import Any

import httpx

CONTROL_PLANE_URL = os.environ.get("CONTROL_PLANE_URL", "http://localhost:8080")
NORTHBOUND_REST_URL = os.environ.get("NORTHBOUND_REST_URL", "http://localhost:8081")
DEFAULT_TENANT = os.environ.get("CF_TENANT", "acme-eu")
DEFAULT_PRINCIPAL = os.environ.get("CF_PRINCIPAL", "spiffe://local/servicenow-rest-client")
DEFAULT_TOKEN = os.environ.get("CF_CONTROL_TOKEN", "")

# Keycloak password-grant defaults — match deploy/local/keycloak/realm-cf.json.
KC_URL = os.environ.get("KC_URL", "http://localhost:8380")
KC_REALM = os.environ.get("KC_REALM", "cf")
KC_CLIENT = os.environ.get("KC_CLIENT", "cf-console")
KC_SECRET = os.environ.get("KC_SECRET", "cf-console-secret")
KC_USER = os.environ.get("KC_USER", "acme-user")
KC_PASS = os.environ.get("KC_PASS", "acme123")

PACKAGE_NAME = "servicenow"
TERMINAL = frozenset({"succeeded", "failed", "cancelled"})


def mint_keycloak_token(
    *,
    kc_url: str,
    realm: str,
    client_id: str,
    client_secret: str,
    username: str,
    password: str,
    scope: str = "openid",
) -> str:
    """Password-grant a token from Keycloak (direct access grants)."""
    endpoint = f"{kc_url}/realms/{realm}/protocol/openid-connect/token"
    resp = httpx.post(
        endpoint,
        data={
            "grant_type": "password",
            "client_id": client_id,
            "client_secret": client_secret,
            "username": username,
            "password": password,
            "scope": scope,
        },
        timeout=15.0,
    )
    resp.raise_for_status()
    return str(resp.json()["access_token"])


def tenant_from_token(token: str, *, claim: str = "cf_tenant") -> str | None:
    """Best-effort decode of a claim from a JWT payload (no verification)."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload))
    except (IndexError, ValueError):
        return None
    val = data.get(claim)
    if isinstance(val, list):
        return val[0] if val else None
    return val


class RunResult:
    def __init__(self, run_id: str, status: str, records: list[Any], error: Any) -> None:
        self.run_id = run_id
        self.status = status
        self.records = records
        self.error = error


def _headers(token: str, principal: str, *, json_body: bool = False) -> dict[str, str]:
    headers = {"x-cf-principal": principal}
    if json_body:
        headers["content-type"] = "application/json"
    if token.strip():
        headers["Authorization"] = f"Bearer {token.strip()}"
    return headers


def _poll_run(
    client: httpx.Client,
    run_id: str,
    *,
    token: str,
    principal: str,
    interval: float,
    timeout: float,
) -> RunResult:
    """Poll GET /v1/runs/{run_id} until terminal. This is THE poll loop."""
    deadline = time.monotonic() + timeout
    attempt = 0
    while time.monotonic() < deadline:
        attempt += 1
        resp = client.get(f"/v1/runs/{run_id}", headers=_headers(token, principal))
        if resp.status_code == 200:
            run = resp.json() or {}
            status = str(run.get("status", ""))
            records = list(run.get("records") or [])
            print(
                f"    [poll #{attempt:>2}] status={status!r} "
                f"records={len(records)}"
            )
            if status in TERMINAL:
                return RunResult(
                    run_id=run_id,
                    status=status,
                    records=records,
                    error=run.get("error_message") or run.get("error_type"),
                )
        elif resp.status_code == 404:
            print(f"    [poll #{attempt:>2}] run not visible yet (404)")
        else:
            print(f"    [poll #{attempt:>2}] unexpected status {resp.status_code}")
        time.sleep(interval)
    return RunResult(run_id, "timeout", [], f"run {run_id} did not finish in {timeout}s")


def run_via_control_plane(
    *,
    tenant: str,
    capability: str,
    tool_input: dict[str, Any],
    instance_id: str | None,
    token: str,
    principal: str,
    interval: float,
    timeout: float,
) -> RunResult:
    with httpx.Client(base_url=CONTROL_PLANE_URL, timeout=15.0) as client:
        # 1) Resolve the instance if not given: list the tenant's servicenow
        #    connections and pick one (the dispatcher does the same).
        if not instance_id:
            print(
                f"[control-plane] GET /v1/connectors?package_name={PACKAGE_NAME}"
                f"&tenant_id={tenant}"
            )
            resp = client.get(
                "/v1/connectors",
                params={"package_name": PACKAGE_NAME, "tenant_id": tenant},
                headers=_headers(token, principal),
            )
            resp.raise_for_status()
            instances = [i for i in (resp.json() or []) if isinstance(i, dict)]
            if not instances:
                raise SystemExit(
                    f"no servicenow connections registered for tenant {tenant!r}; "
                    "run deploy/local/fixtures/servicenow/register.sh first."
                )
            if len(instances) > 1:
                handles = ", ".join(
                    f"{i.get('handle') or i.get('name')}={i.get('id')}"
                    for i in instances
                )
                print(
                    f"    multiple connections found ({handles}); using the first. "
                    "Pass --instance-id to choose."
                )
            instance_id = str(instances[0].get("id"))
            print(
                f"    selected instance {instance_id} "
                f"(name={instances[0].get('name')!r})"
            )

        # 2) Start the run.
        idem = f"servicenow-rest-{uuid.uuid4().hex[:16]}"
        print(f"[control-plane] POST /v1/connectors/{instance_id}:execute")
        print(f"    capability={capability!r} input={tool_input} idem={idem}")
        exec_resp = client.post(
            f"/v1/connectors/{instance_id}:execute",
            headers=_headers(token, principal, json_body=True),
            json={
                "capability": capability,
                "input": tool_input,
                "idempotency_key": idem,
            },
        )
        if exec_resp.status_code != 200:
            raise SystemExit(
                f":execute returned {exec_resp.status_code}: {exec_resp.text}"
            )
        run_id = str((exec_resp.json() or {}).get("run_id"))
        print(f"    run_id={run_id} — now polling for the result:")

        # 3) Poll until terminal.
        return _poll_run(
            client,
            run_id,
            token=token,
            principal=principal,
            interval=interval,
            timeout=timeout,
        )


def run_via_northbound(
    *,
    connection_id: str,
    capability: str,
    tool_input: dict[str, Any],
    token: str,
    principal: str,
    interval: float,
    timeout: float,
) -> RunResult:
    with httpx.Client(base_url=NORTHBOUND_REST_URL, timeout=15.0) as client:
        idem = f"servicenow-rest-{uuid.uuid4().hex[:16]}"
        path = f"/v1/connections/{connection_id}/actions/{capability}"
        print(f"[northbound] POST {path}  (Idempotency-Key: {idem})")
        headers = _headers(token, principal, json_body=True)
        headers["Idempotency-Key"] = idem
        resp = client.post(path, headers=headers, json={"input": tool_input})
        if resp.status_code != 202:
            raise SystemExit(f"action dispatch returned {resp.status_code}: {resp.text}")
        handle = resp.json() or {}
        run_id = str(handle.get("run_id"))
        print(f"    202 Accepted run_id={run_id} status={handle.get('status')!r}")
        print("    now polling for the result:")
        return _poll_run(
            client,
            run_id,
            token=token,
            principal=principal,
            interval=interval,
            timeout=timeout,
        )


def _parse_kv(pairs: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for pair in pairs:
        if "=" not in pair:
            raise SystemExit(f"--input must be KEY=VALUE, got {pair!r}")
        key, raw = pair.split("=", 1)
        try:
            out[key] = json.loads(raw)
        except json.JSONDecodeError:
            out[key] = raw
    return out


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="REST test client for servicenow.")
    parser.add_argument(
        "--mode",
        choices=("control-plane", "northbound"),
        default="control-plane",
    )
    parser.add_argument("--tenant", default=DEFAULT_TENANT)
    parser.add_argument("--principal", default=DEFAULT_PRINCIPAL)
    parser.add_argument("--token", default=DEFAULT_TOKEN)
    parser.add_argument(
        "--no-login",
        action="store_true",
        help="Do not auto-mint a Keycloak token (use for a dev-mode server).",
    )
    parser.add_argument("--kc-url", default=KC_URL)
    parser.add_argument("--kc-realm", default=KC_REALM)
    parser.add_argument("--kc-client", default=KC_CLIENT)
    parser.add_argument("--kc-secret", default=KC_SECRET)
    parser.add_argument("--kc-user", default=KC_USER)
    parser.add_argument("--kc-pass", default=KC_PASS)
    parser.add_argument(
        "--capability",
        default="list_incidents",
        help="list_incidents | list_changes | get_record",
    )
    parser.add_argument(
        "--input",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="Capability input (repeatable). e.g. --input sys_id=<id> --input table=incident",
    )
    parser.add_argument(
        "--instance-id",
        default=None,
        help="control-plane mode: connector instance id (else auto-picked).",
    )
    parser.add_argument(
        "--connection-id",
        default="acme-servicenow-dev",
        help="northbound mode: the connection id.",
    )
    parser.add_argument("--poll-interval", type=float, default=1.0)
    parser.add_argument("--timeout", type=float, default=120.0)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv if argv is not None else sys.argv[1:])
    tool_input = _parse_kv(args.input)

    token = args.token
    tenant = args.tenant
    if not token.strip() and not args.no_login:
        try:
            print(
                f"[login] minting Keycloak token: {args.kc_user}@{args.kc_realm} "
                f"via {args.kc_url}"
            )
            token = mint_keycloak_token(
                kc_url=args.kc_url,
                realm=args.kc_realm,
                client_id=args.kc_client,
                client_secret=args.kc_secret,
                username=args.kc_user,
                password=args.kc_pass,
            )
            claimed = tenant_from_token(token)
            if claimed:
                tenant = claimed
            print(f"[login] token acquired (cf_tenant={tenant!r})")
        except httpx.HTTPError as exc:
            print(
                f"[login] could not mint a token ({exc}). Proceeding without one "
                "— this only works against a dev-mode server.",
                file=sys.stderr,
            )

    try:
        if args.mode == "control-plane":
            result = run_via_control_plane(
                tenant=tenant,
                capability=args.capability,
                tool_input=tool_input,
                instance_id=args.instance_id,
                token=token,
                principal=args.principal,
                interval=args.poll_interval,
                timeout=args.timeout,
            )
        else:
            result = run_via_northbound(
                connection_id=args.connection_id,
                capability=args.capability,
                tool_input=tool_input,
                token=token,
                principal=args.principal,
                interval=args.poll_interval,
                timeout=args.timeout,
            )
    except httpx.HTTPError as exc:
        print(f"\nHTTP error: {exc}", file=sys.stderr)
        return 2

    print(f"\n[done] run_id={result.run_id} status={result.status}")
    if result.status != "succeeded":
        print(f"[done] error: {result.error}", file=sys.stderr)
    print(f"[done] {len(result.records)} record(s):")
    print(json.dumps(result.records, indent=2, default=str))
    return 0 if result.status == "succeeded" else 1


if __name__ == "__main__":
    raise SystemExit(main())
