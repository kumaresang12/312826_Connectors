"""Composition root: build the tool catalog + dispatcher from settings.

Kept out of :func:`northbound_mcp.app.create_app` so the app factory
stays pure (tests inject their own catalog/dispatcher) while the
``python -m northbound_mcp`` entry point gets a real, runtime-wired
server when the ``CF_MCP_*`` knobs are set.

Exposure is an **explicit whitelist** (MCP is a sharp, LLM-facing
surface — zero-exposure by default). There are two ways to declare it:

* ``CF_MCP_EXPOSURE`` — the manifest-driven path. Names the capabilities
  to expose; titles and descriptions are read from the published
  connector version. Scales to the whole catalog without hand-written
  metadata. See :mod:`northbound_mcp.exposure`.
* ``CF_MCP_SEED_GITHUB`` / ``CF_MCP_SEED_S3`` — the original hand-written
  entries, kept because they carry real input JSON-Schemas that manifests
  cannot express yet (manifests declare a schema *reference*, not an
  inline schema). Those schemas are reused as overrides by the
  manifest-driven path, so a github tool built from a manifest is still
  fully typed.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence

import httpx

from northbound_mcp.catalog import ExposedCapability, ToolCatalog
from northbound_mcp.control_plane_dispatch import ControlPlaneBridgeDispatcher
from northbound_mcp.dispatch import Dispatcher
from northbound_mcp.exposure import (
    ExposureRule,
    ManifestCapability,
    ManifestVersion,
    build_catalog_from_rules,
    connection_map,
    parse_exposure,
)
from northbound_mcp.settings import Settings
from northbound_mcp.sidekick import ConnectionProvider

log = logging.getLogger(__name__)

# JSON-Schemas for each github tool's input. Deliberately small +
# permissive (``additionalProperties`` allowed) — enough for an LLM to
# fill sensible arguments without a schema-registry round-trip.
_PAGINATION_PROPS: dict[str, object] = {
    "per_page": {"type": "integer", "minimum": 1, "maximum": 100},
    "max_events": {
        "type": "integer",
        "minimum": 1,
        "description": "Cap on records emitted (stops pagination early).",
    },
}


def _github_entries(settings: Settings) -> tuple[ExposedCapability, ...]:
    tenant = settings.github_tenant
    version = settings.github_connector_version
    common = {"tenant": tenant, "connector": "github", "connector_version": version}
    return (
        ExposedCapability(
            **common,
            capability="list_issues",
            title="GitHub · list issues",
            description=(
                "List repository issues (pull requests filtered out). "
                "Paginated; honours state/since/per_page/max_events."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "state": {"type": "string", "enum": ["open", "closed", "all"]},
                    "since": {"type": "string", "format": "date-time"},
                    **_PAGINATION_PROPS,
                },
            },
        ),
        ExposedCapability(
            **common,
            capability="list_pull_requests",
            title="GitHub · list pull requests",
            description="List repository pull requests. Paginated; honours state.",
            input_schema={
                "type": "object",
                "properties": {
                    "state": {"type": "string", "enum": ["open", "closed", "all"]},
                    **_PAGINATION_PROPS,
                },
            },
        ),
        ExposedCapability(
            **common,
            capability="list_commits",
            title="GitHub · list commits",
            description=(
                "List commits on the default (or given) branch. Paginated; "
                "honours since and sha (branch/ref)."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "sha": {"type": "string", "description": "Branch or ref."},
                    "since": {"type": "string", "format": "date-time"},
                    **_PAGINATION_PROPS,
                },
            },
        ),
        ExposedCapability(
            **common,
            capability="get_issue",
            title="GitHub · get one issue",
            description="Fetch a single issue by its number.",
            input_schema={
                "type": "object",
                "properties": {"number": {"type": "integer", "minimum": 1}},
                "required": ["number"],
            },
        ),
        ExposedCapability(
            **common,
            capability="get_repo",
            title="GitHub · get repository",
            description="Fetch the repository's metadata object.",
            input_schema={"type": "object", "properties": {}},
        ),
    )


def _s3_entries(settings: Settings) -> tuple[ExposedCapability, ...]:
    tenant = settings.s3_tenant
    version = settings.s3_connector_version
    common = {"tenant": tenant, "connector": "aws-s3", "connector_version": version}
    return (
        ExposedCapability(
            **common,
            capability="list_objects",
            title="AWS S3 · list objects",
            description=(
                "List objects under the connection's bucket/prefix. "
                "Read-only; paginated. Optionally narrow with a sub-prefix "
                "or cap the number of keys."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "prefix": {
                        "type": "string",
                        "description": (
                            "Key prefix to list under (defaults to the "
                            "connection's configured prefix)."
                        ),
                    },
                    "max_keys": {"type": "integer", "minimum": 1, "maximum": 1000},
                    "max_events": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "Cap on records emitted (stops pagination early).",
                    },
                    "start_after": {
                        "type": "string",
                        "description": "Return keys lexicographically after this one.",
                    },
                },
            },
        ),
        ExposedCapability(
            **common,
            capability="get_object",
            title="AWS S3 · get object",
            description=(
                "Fetch a single object's bytes (base64) plus metadata by key. "
                "Read-only. Large bodies are truncated at the connector's byte cap."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "key": {
                        "type": "string",
                        "description": "Full object key (e.g. 'ingest/orders.jsonl').",
                    },
                    "max_bytes": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "Cap on bytes returned; body is truncated beyond it.",
                    },
                },
                "required": ["key"],
            },
        ),
    )


def build_catalog(settings: Settings) -> ToolCatalog:
    """Return the hand-seeded tool catalog for the given settings.

    The offline path: no control-plane round-trip, so it stays usable in
    tests and in a bare boot. :func:`build_catalog_async` supersedes it
    when ``CF_MCP_EXPOSURE`` is set.
    """

    entries: tuple[ExposedCapability, ...] = ()
    if settings.seed_github:
        entries += _github_entries(settings)
    if settings.seed_s3:
        entries += _s3_entries(settings)
    return ToolCatalog(entries=entries)


def schema_overrides(settings: Settings) -> dict[tuple[str, str], dict[str, object]]:
    """Hand-written input schemas, keyed by ``(connector, capability)``.

    Read back off the seeded entries rather than duplicated, so the
    manifest-driven catalog inherits the same schemas the hand-written
    one advertises. Every connector without an entry here gets the
    permissive object schema.
    """

    out: dict[tuple[str, str], dict[str, object]] = {}
    for entry in _github_entries(settings) + _s3_entries(settings):
        out[(entry.connector, entry.capability)] = entry.input_schema
    return out


def _version_sort_key(version: str) -> tuple[int, ...]:
    """Sort key for a ``MAJOR.MINOR.PATCH`` string.

    Pre-release and build suffixes are dropped before comparison; an
    unparseable version sorts lowest so a malformed row can never win the
    "newest published version" selection.
    """

    core = version.split("-", 1)[0].split("+", 1)[0]
    parts: list[int] = []
    for chunk in core.split("."):
        if not chunk.isdigit():
            return (-1,)
        parts.append(int(chunk))
    return tuple(parts)


def _parse_capabilities(raw: object) -> tuple[ManifestCapability, ...]:
    if not isinstance(raw, list):
        return ()
    out: list[ManifestCapability] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        mode = item.get("mode")
        if not isinstance(name, str) or not isinstance(mode, str):
            continue
        classification = item.get("classification")
        out.append(
            ManifestCapability(
                name=name,
                display_name=str(item.get("display_name") or name),
                description=str(item.get("description") or name),
                mode=mode,
                classification=(classification if isinstance(classification, str) else None),
            )
        )
    return tuple(out)


async def fetch_manifest(
    client: httpx.AsyncClient, connector: str, *, token: str = ""
) -> ManifestVersion | None:
    """Return the newest published version of ``connector``, or ``None``.

    ``None`` covers every unhappy path — unpublished connector, control
    plane down, malformed payload — because the caller's response to all
    of them is the same: skip that connector's tools and say so.
    """

    headers = {"x-cf-principal": "spiffe://mcp/_catalog"}
    if token.strip():
        headers["Authorization"] = f"Bearer {token.strip()}"
    try:
        resp = await client.get(f"/v1/packages/{connector}/versions", headers=headers)
    except httpx.HTTPError as exc:
        log.warning("catalog: fetching %s manifest failed: %s", connector, exc)
        return None
    if resp.status_code != httpx.codes.OK:
        log.warning("catalog: fetching %s manifest returned %s", connector, resp.status_code)
        return None

    body = resp.json() or []
    items = body.get("items", body) if isinstance(body, dict) else body
    versions = [i for i in items if isinstance(i, dict) and i.get("version")]
    if not versions:
        return None
    # The registry does not promise an ordering, and it currently returns
    # oldest-first — picking items[0] would pin every tool to a connector's
    # very first release.
    newest = max(versions, key=lambda i: _version_sort_key(str(i["version"])))
    return ManifestVersion(
        version=str(newest["version"]),
        capabilities=_parse_capabilities(newest.get("capabilities")),
    )


async def _fetch_all_manifests(
    settings: Settings, connectors: Sequence[str]
) -> dict[str, ManifestVersion]:
    """Read every needed manifest, retrying while the control plane warms up.

    ``depends_on`` in compose waits for the container to start, not for it
    to accept connections, so a cold boot reliably loses the first attempt.
    Retrying only while *nothing* has resolved keeps a genuinely
    unpublished connector from costing the full backoff.
    """

    manifests: dict[str, ManifestVersion] = {}
    attempts = max(1, settings.catalog_fetch_attempts)
    for attempt in range(1, attempts + 1):
        async with httpx.AsyncClient(base_url=settings.control_plane_url, timeout=10.0) as client:
            for connector in connectors:
                if connector in manifests:
                    continue
                manifest = await fetch_manifest(client, connector, token=settings.control_token)
                if manifest is not None:
                    manifests[connector] = manifest
        if manifests or attempt == attempts:
            break
        log.warning(
            "catalog: no manifests yet (attempt %d/%d); retrying in %.1fs",
            attempt,
            attempts,
            settings.catalog_fetch_backoff_seconds,
        )
        await asyncio.sleep(settings.catalog_fetch_backoff_seconds)
    return manifests


async def build_catalog_async(settings: Settings) -> ToolCatalog:
    """Build the catalog from ``CF_MCP_EXPOSURE`` plus published manifests.

    Falls back to :func:`build_catalog` when no exposure policy is set, or
    when there is no control plane to read manifests from — the seeded
    github/s3 tools are better than an empty server.
    """

    rules = parse_exposure(settings.exposure)
    if not rules:
        return build_catalog(settings)
    if not settings.control_plane_url:
        log.warning(
            "catalog: CF_MCP_EXPOSURE is set but CF_MCP_CONTROL_PLANE_URL is "
            "not; falling back to the seeded catalog"
        )
        return build_catalog(settings)

    connectors = sorted({rule.connector for rule in rules})
    manifests = await _fetch_all_manifests(settings, connectors)
    if not manifests:
        # Nothing resolved at all — in practice the control plane not being
        # up yet rather than an empty registry. Serving the seeded tools
        # beats serving none, and the operator gets a loud log either way.
        log.error(
            "catalog: no manifests could be read from %s; falling back to the seeded catalog",
            settings.control_plane_url,
        )
        return build_catalog(settings)

    catalog = build_catalog_from_rules(
        rules=rules,
        manifests=manifests,
        schema_overrides=schema_overrides(settings),
        on_warning=lambda message: log.warning("catalog: %s", message),
    )
    log.info(
        "catalog: exposing %d tool(s) across %d connector(s)",
        len(catalog.entries),
        len(manifests),
    )
    return catalog


def _exposure_rules(settings: Settings) -> tuple[ExposureRule, ...]:
    """Parsed exposure rules, or ``()`` when none are configured."""
    return parse_exposure(settings.exposure)


def build_dispatcher(settings: Settings) -> Dispatcher | None:
    """Return the runtime-wired dispatcher, or ``None`` to keep the default.

    A dispatcher is only built when a control-plane URL is configured;
    otherwise ``create_app`` falls back to the in-memory echo dispatcher.
    """

    if not settings.control_plane_url:
        return None
    # A whitelist value may be a single connection name or a comma-list of
    # names (§4.2). The ``*_connections`` knob supersedes the single-name
    # default when set, enabling per-call selection via a Connection Handle.
    connection_names: dict[tuple[str, str], str] = {}
    if settings.seed_github:
        connection_names[(settings.github_tenant, "github")] = (
            settings.github_connections or settings.github_connection
        )
    if settings.seed_s3:
        connection_names[(settings.s3_tenant, "aws-s3")] = (
            settings.s3_connections or settings.s3_connection
        )
    # Exposure rules win: they are the same source the catalog is built
    # from, so a tool that appears in ``tools/list`` always has a
    # connection to dispatch against.
    connection_names.update(connection_map(_exposure_rules(settings)))
    return ControlPlaneBridgeDispatcher(
        base_url=settings.control_plane_url,
        connection_names=connection_names,
        timeout_seconds=settings.dispatch_timeout_seconds,
        control_token=settings.control_token,
    )


def build_connection_provider(settings: Settings) -> ConnectionProvider | None:
    """Return a control-plane-backed connection provider for cf-sidekick.

    Lets discovery (B-D2) enrich matches with the tenant's exposed
    connection handles. ``None`` when no control-plane URL is configured —
    discovery still works, it just omits the ``connections`` list.
    """

    if not settings.control_plane_url:
        return None
    base_url = settings.control_plane_url
    token = settings.control_token.strip()

    async def provider(tenant: str, connector: str) -> list[dict[str, str]]:
        principal = f"spiffe://mcp/{connector}/_discover"
        headers = {"x-cf-principal": principal}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        async with httpx.AsyncClient(base_url=base_url, timeout=5.0) as client:
            resp = await client.get(
                "/v1/connectors",
                params={"package_name": connector, "tenant_id": tenant},
                headers=headers,
            )
            if resp.status_code != httpx.codes.OK:
                return []
            out: list[dict[str, str]] = []
            for inst in resp.json() or []:
                if not isinstance(inst, dict):
                    continue
                handle = inst.get("handle")
                name = inst.get("name")
                if handle and name:
                    out.append({"handle": str(handle), "name": str(name)})
            return out

    return provider


__all__ = ["build_catalog", "build_connection_provider", "build_dispatcher"]
