#!/usr/bin/env python3
"""Minimal MCP test client for the aws-s3 connector.

What it exercises
-----------------
This talks JSON-RPC 2.0 to ``northbound-mcp`` over ``POST /mcp`` — the
exact surface an LLM agent uses. It walks the standard handshake:

    initialize      -> negotiate protocol version
    tools/list      -> discover exposed tools (aws-s3__list_objects, ...)
    tools/call      -> invoke a tool and read back the records

Where is the polling?
---------------------
There is NO client-side poll loop here, and that is the point worth
understanding: ``tools/call`` is *synchronous* from the caller's view.
Inside ``northbound-mcp`` the ``ControlPlaneBridgeDispatcher`` does the
work the diagram describes:

    tools/call
      -> control-plane  POST /v1/connectors/{id}:execute      (kicks off a run)
      -> control-plane  GET  /v1/runs/{run_id}  (polled until terminal) <-- poll
      <- records
    <- single JSON-RPC response carrying {"records": [...]}

So the agent blocks on one HTTP request and the server hides the poll.
If you want to *see* the poll loop with your own eyes, run the sibling
``rest_client.py`` which drives the control-plane execute+poll directly.

Auth (local keycloak stack)
---------------------------
When the stack is brought up via ``deploy/local/up.sh`` the MCP gateway
runs in ``keycloak`` auth_mode, so a bearer token is mandatory (otherwise
you get ``-32003 Authorization: Bearer <token> is required``). This client
mints one for you via the realm's password grant (client ``cf-console``,
user ``acme-user``) unless you pass ``--token`` or ``--no-login``.

The minted token carries ``cf_tenant=acme-eu`` — which is exactly the
tenant the MCP catalog is seeded for (``CF_MCP_S3_TENANT=acme-eu``,
connection ``acme-s3-accenture``). The dev tenant has **no** S3 tools
exposed, so ``acme-eu`` is the right tenant here.

Usage
-----
    # verified against the local keycloak stack (tenant acme-eu, two S3
    # connections exposed so a `connection` handle is required):
    python3 clients/connectors/s3/mcp_client.py --tool aws-s3__get_object \
        --arg "key=ingest/S3 Billing.docx" --arg connection=acme-s3-accenture

    # list objects under the connection's configured prefix
    python mcp_client.py --tool aws-s3__list_objects

    # get one object's body/metadata
    python mcp_client.py --tool aws-s3__get_object --arg "key=ingest/S3 Billing.docx"

    # pick a specific connection when >1 is exposed for the tenant
    python mcp_client.py --tool aws-s3__get_object \
        --arg "key=ingest/S3 Billing.docx" --arg connection=acme-s3-accenture

    # bypass auto-login and use your own token (or a dev-mode server)
    python mcp_client.py --token "$MY_JWT" --tool aws-s3__list_objects
    python mcp_client.py --no-login --tenant dev --tool aws-s3__list_objects

Env knobs (all overridable by flags):
    MCP_BASE_URL   default http://localhost:8084
    CF_TENANT      default acme-eu (overridden by the token's cf_tenant)
    CF_MCP_TOKEN   pre-minted bearer; skips auto-login when set
    KC_URL         default http://localhost:8380  (Keycloak base)
    KC_REALM/KC_CLIENT/KC_SECRET/KC_USER/KC_PASS  password-grant inputs
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import uuid
from typing import Any

import httpx

DEFAULT_BASE_URL = os.environ.get("MCP_BASE_URL", "http://localhost:8084")
DEFAULT_TENANT = os.environ.get("CF_TENANT", "acme-eu")
DEFAULT_TOKEN = os.environ.get("CF_MCP_TOKEN", "")

# Keycloak password-grant defaults — match deploy/local/keycloak/realm-cf.json.
KC_URL = os.environ.get("KC_URL", "http://localhost:8380")
KC_REALM = os.environ.get("KC_REALM", "cf")
KC_CLIENT = os.environ.get("KC_CLIENT", "cf-console")
KC_SECRET = os.environ.get("KC_SECRET", "cf-console-secret")
KC_USER = os.environ.get("KC_USER", "acme-user")
KC_PASS = os.environ.get("KC_PASS", "acme123")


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


class MCPError(RuntimeError):
    """A JSON-RPC error envelope came back instead of a result."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.data = data


class MCPClient:
    """Tiny JSON-RPC 2.0 client for the ``POST /mcp`` transport."""

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        *,
        tenant: str = DEFAULT_TENANT,
        token: str = DEFAULT_TOKEN,
        timeout: float = 320.0,
    ) -> None:
        # tools/call blocks while the server polls the run to completion,
        # so the HTTP read timeout must exceed the server's poll budget
        # (control-plane dispatcher default is 60s; we give generous slack).
        self._client = httpx.Client(base_url=base_url, timeout=timeout)
        self._tenant = tenant
        self._token = token

    def _headers(self) -> dict[str, str]:
        headers = {
            "content-type": "application/json",
            # Correlate this call end-to-end in traces/audit.
            "Traceparent": f"mcp-trace-{uuid.uuid4().hex[:16]}",
        }
        if self._token.strip():
            # keycloak mode: the tenant comes from the token. Sending a
            # conflicting X-CF-Tenant would trip the tenant_mismatch 403,
            # so we omit it and let the token drive.
            headers["Authorization"] = f"Bearer {self._token.strip()}"
        else:
            # dev mode: no token, so the tenant is read from this header.
            headers["X-CF-Tenant"] = self._tenant
        return headers

    def _rpc(self, method: str, params: dict[str, Any] | None = None) -> Any:
        envelope = {
            "jsonrpc": "2.0",
            "id": uuid.uuid4().hex,
            "method": method,
            "params": params or {},
        }
        resp = self._client.post("/mcp", headers=self._headers(), json=envelope)
        resp.raise_for_status()
        body = resp.json()
        if body.get("error"):
            err = body["error"]
            raise MCPError(err.get("code", 0), err.get("message", ""), err.get("data"))
        return body.get("result")

    # -- MCP methods ------------------------------------------------------

    def initialize(self) -> dict[str, Any]:
        return self._rpc(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "cf-s3-mcp-test-client", "version": "0.1.0"},
            },
        )

    def list_tools(self) -> list[dict[str, Any]]:
        return self._rpc("tools/list").get("tools", [])

    def call_tool(
        self, name: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        """Invoke a tool. Returns the raw MCP result.

        The result shape (on success) is::

            {"content": [{"type": "json", "json": {"records": [...]}}],
             "isError": false, "runId": "mcp-..."}
        """
        return self._rpc("tools/call", {"name": name, "arguments": arguments})

    def close(self) -> None:
        self._client.close()


def _records_from_result(result: dict[str, Any]) -> list[Any]:
    """Pull the records list out of the MCP tool-result content block."""
    for block in result.get("content", []):
        if block.get("type") == "json":
            payload = block.get("json", {})
            if isinstance(payload, dict) and "records" in payload:
                return list(payload["records"])
    return []


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="MCP test client for aws-s3.")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--tenant", default=DEFAULT_TENANT)
    parser.add_argument("--token", default=DEFAULT_TOKEN, help="Bearer (keycloak mode).")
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
        "--tool",
        default="aws-s3__list_objects",
        help="Tool name, e.g. aws-s3__list_objects / aws-s3__get_object.",
    )
    parser.add_argument(
        "--arg",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="Tool argument (repeatable). e.g. --arg key=ingest/report.csv",
    )
    parser.add_argument(
        "--list-tools",
        action="store_true",
        help="Just print the tenant's exposed tools and exit.",
    )
    return parser.parse_args(argv)


def _parse_kv(pairs: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for pair in pairs:
        if "=" not in pair:
            raise SystemExit(f"--arg must be KEY=VALUE, got {pair!r}")
        key, raw = pair.split("=", 1)
        # Allow JSON values (numbers, bools, arrays); fall back to string.
        try:
            out[key] = json.loads(raw)
        except json.JSONDecodeError:
            out[key] = raw
    return out


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv if argv is not None else sys.argv[1:])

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
                "— this only works against a dev-mode MCP server.",
                file=sys.stderr,
            )

    client = MCPClient(args.base_url, tenant=tenant, token=token)
    args.tenant = tenant  # so downstream messages show the effective tenant
    try:
        info = client.initialize()
        server = info.get("serverInfo", {})
        print(
            f"[initialize] connected to {server.get('name')} "
            f"v{server.get('version')} (protocol {info.get('protocolVersion')})"
        )

        tools = client.list_tools()
        names = [t.get("name") for t in tools]
        print(f"[tools/list] {len(tools)} tool(s) exposed to tenant {args.tenant!r}:")
        for t in tools:
            print(f"    - {t.get('name')}: {t.get('title')}")
        if args.list_tools:
            return 0
        if args.tool not in names:
            print(
                f"\nWARNING: tool {args.tool!r} is not in the tenant's catalog; "
                "calling anyway (server will reject with -32002 if unexposed).",
                file=sys.stderr,
            )

        arguments = _parse_kv(args.arg)
        print(f"\n[tools/call] {args.tool} arguments={arguments}")
        print("             (blocking — server polls the run to completion) ...")
        result = client.call_tool(args.tool, arguments)
        records = _records_from_result(result)
        print(f"[tools/call] runId={result.get('runId')} records={len(records)}")
        print(json.dumps(records, indent=2, default=str))
        return 0
    except MCPError as exc:
        print(f"\nMCP error {exc}", file=sys.stderr)
        if exc.data:
            print(json.dumps(exc.data, indent=2, default=str), file=sys.stderr)
        return 1
    except httpx.HTTPError as exc:
        print(f"\nHTTP error talking to {args.base_url}: {exc}", file=sys.stderr)
        return 2
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
