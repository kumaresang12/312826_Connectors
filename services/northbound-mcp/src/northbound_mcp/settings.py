"""Runtime settings for northbound-mcp."""

from __future__ import annotations

from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """MCP server settings.

    ``auth_mode`` controls the OAuth 2.1 resource-server behaviour:

    - ``"dev"`` (default) accepts any request that carries an
      ``X-CF-Tenant`` header; ``Authorization: Bearer`` is optional and
      never verified. Used by unit tests and local development.
    - ``"keycloak"`` requires a valid JWT via ``Authorization: Bearer``.
      The token's ``cf_tenant`` claim wins; if ``X-CF-Tenant`` is also
      present it MUST equal the token tenant or the request is rejected.

    ``require_scope_for_tools_call`` (default True in production, forced
    False in dev) gates ``tools/call`` on the token carrying
    ``mcp:call:<connector>__<capability>`` or the connector-wide wildcard
    ``mcp:call:<connector>__*``.
    """

    model_config = SettingsConfigDict(env_prefix="CF_MCP_", extra="ignore")

    server_name: str = "connector-framework"
    server_version: str = "0.1.0"

    # Highest MCP protocol version this server implements. Clients that
    # request a newer version get the current one back in ``initialize``
    # (per spec's "server MUST return the highest version it supports").
    protocol_version: str = "2024-11-05"

    # ------------------------------------------------------------------
    # Auth (Phase 8)
    # ------------------------------------------------------------------
    auth_mode: Literal["dev", "keycloak"] = "dev"
    require_scope_for_tools_call: bool = True

    # Keycloak realm — only consulted when auth_mode == "keycloak".
    keycloak_issuer: str = ""
    keycloak_audience: str = ""
    keycloak_tenant_claim: str = "cf_tenant"
    keycloak_jwks_uri: str = ""  # empty => derive from issuer
    keycloak_leeway_seconds: int = 60

    # ------------------------------------------------------------------
    # Runtime bridge + tool seeding (control-plane :execute path)
    # ------------------------------------------------------------------
    #: Control-plane base URL. When set (with a seeded catalog) the app
    #: swaps the in-memory echo dispatcher for the real
    #: ``ControlPlaneBridgeDispatcher``. Empty ⇒ stay on the echo stub
    #: (default; keeps unit tests and a bare boot self-contained).
    control_plane_url: str = ""

    #: Bearer token (PAT) the bridge presents to a Keycloak-mode control
    #: plane on its ``/v1/connectors`` + ``/v1/runs`` calls. In dev /
    #: header-trust mode this stays empty and only ``x-cf-principal`` is
    #: sent. Honours ``CF_MCP_CONTROL_TOKEN``. The ``x-cf-principal`` header
    #: is still sent alongside so the ``mcp.tool.invoked`` audit records the
    #: tool even when a service PAT authenticates the call.
    control_token: str = ""

    #: Manifest-driven exposure policy (``CF_MCP_EXPOSURE``), a JSON array
    #: of rules::
    #:
    #:     [{"connector": "servicenow", "tenant": "acme-eu",
    #:       "connections": "acme-servicenow-dev",
    #:       "capabilities": ["list_incidents", "get_record"]}]
    #:
    #: Titles and descriptions come from the published connector version,
    #: so only the *decision* lives here. Supersedes the per-connector
    #: ``seed_*`` knobs below when set; empty ⇒ fall back to them.
    exposure: str = ""

    #: How many times to sweep the package registry for the manifests the
    #: exposure policy needs. ``depends_on`` waits for the control plane to
    #: start, not to listen, so a cold boot loses the first attempt.
    catalog_fetch_attempts: int = 10
    catalog_fetch_backoff_seconds: float = 3.0

    #: When true, seed the github connector's read capabilities as MCP
    #: tools (explicit whitelist — MCP stays zero-exposure by default).
    #: Honours ``CF_MCP_SEED_GITHUB``. Superseded by ``exposure``.
    seed_github: bool = False

    #: The tenant + connection name the seeded github tools run against.
    #: Must be an existing connection registered via the console/API.
    github_tenant: str = "dev"
    github_connection: str = "github-public"
    github_connector_version: str = "0.2.0"
    #: Optional comma-list of exposed github connections (§4.2). When set,
    #: it supersedes ``github_connection`` and enables per-call connection
    #: selection via a Connection Handle (``connection`` tool arg). With >1
    #: exposed and no handle, the dispatcher returns ``ConnectionHandleRequired``.
    #: Honours ``CF_MCP_GITHUB_CONNECTIONS`` (e.g. ``github-public,github-acme``).
    github_connections: str = ""

    #: When true, seed the aws-s3 connector's read capabilities
    #: (``list_objects`` + ``get_object``) as MCP tools. Same explicit-
    #: whitelist model as github. Honours ``CF_MCP_SEED_S3``.
    seed_s3: bool = False

    #: The tenant + connection name the seeded aws-s3 tools run against.
    #: Must be an existing connection registered via the console/API.
    s3_tenant: str = "dev"
    s3_connection: str = "aws-s3-demo"
    s3_connector_version: str = "0.1.0"
    #: Optional comma-list of exposed aws-s3 connections (§4.2). When set,
    #: supersedes ``s3_connection`` — e.g. ``CF_MCP_S3_CONNECTIONS`` =
    #: ``aws-s3-prod,aws-s3-eu`` exposes both buckets; the agent selects one
    #: with a ``connection`` handle.
    s3_connections: str = ""

    #: How long the bridge polls the control-plane run for a terminal
    #: status before returning a ``TOOL_DISPATCH_FAILED``.
    dispatch_timeout_seconds: float = 60.0
