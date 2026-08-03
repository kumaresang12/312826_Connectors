"""``cf-sidekick`` — embedded discovery server (B-D2).

Our equivalent of Pinkfish's ``pinkfish-sidekick``: two meta-tools that help
an agent go from a plain-English task to the right ``(tool, connection)``
without hard-coding tool names (see docs/connectors/connector_discovery.md §3).

- ``cf-sidekick__capabilities_discover`` — natural-language search over the
  tenant's exposed tool catalog (v1 = deterministic lexical scoring, zero
  external deps, offline, unit-testable).
- ``cf-sidekick__capability_details`` — full input schema(s) for named tools
  plus whether a Connection Handle is required (§2.4 rules).

These tools carry **no connection** and never dispatch to a connector; they
only read the whitelisted catalog and (optionally) the tenant's connection
list. Results are always **scoped to the caller's tenant** — tenant A never
sees tenant B's tools or handles (§3.1).
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from typing import Any

from northbound_mcp.catalog import ExposedCapability, ToolCatalog

SIDEKICK_CONNECTOR = "cf-sidekick"
DISCOVER_TOOL = "cf-sidekick__capabilities_discover"
DETAILS_TOOL = "cf-sidekick__capability_details"

#: Provider that returns the tenant's exposed connections for a connector as
#: a list of ``{"handle": ..., "name": ...}`` dicts. Injected so discovery is
#: offline-testable (no provider → connections omitted, handle "not required").
ConnectionProvider = Callable[[str, str], Awaitable[list[dict[str, str]]]]

_TOKEN_RE = re.compile(r"[a-z0-9]+")

# Score weights: a query token hitting the tool name/connector is worth more
# than the title, which beats a description-only hit. Normalised by the best
# achievable score so results land in a stable 0..1 range.
_W_NAME = 3.0
_W_TITLE = 2.0
_W_DESC = 1.0


def _tokenize(text: str) -> set[str]:
    return set(_TOKEN_RE.findall(text.lower()))


def _score(query_tokens: set[str], entry: ExposedCapability) -> float:
    if not query_tokens:
        return 0.0
    name_tokens = _tokenize(f"{entry.tool_name()} {entry.connector} {entry.capability}")
    title_tokens = _tokenize(entry.title)
    desc_tokens = _tokenize(entry.description)
    raw = 0.0
    for qt in query_tokens:
        if qt in name_tokens:
            raw += _W_NAME
        elif qt in title_tokens:
            raw += _W_TITLE
        elif qt in desc_tokens:
            raw += _W_DESC
    return raw / (_W_NAME * len(query_tokens))


def sidekick_tools() -> list[dict[str, Any]]:
    """The two discovery tools, shaped as MCP ``Tool`` objects for tools/list."""
    return [
        {
            "name": DISCOVER_TOOL,
            "title": "cf-sidekick · discover capabilities",
            "description": (
                "Find the right connector tool (and which connection to use) "
                "from a plain-English task. Returns ranked matches scoped to "
                "your tenant. No connection required to call this."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Plain-English description of the task.",
                    },
                    "limit": {"type": "integer", "minimum": 1, "maximum": 25},
                },
                "required": ["query"],
            },
        },
        {
            "name": DETAILS_TOOL,
            "title": "cf-sidekick · capability details",
            "description": (
                "Return full input schemas for named tools, plus whether a "
                "Connection Handle is required. No connection required."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "tools": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Tool names to describe.",
                    }
                },
                "required": ["tools"],
            },
        },
    ]


def is_sidekick_tool(name: str) -> bool:
    return name in (DISCOVER_TOOL, DETAILS_TOOL)


async def _connections_for(
    provider: ConnectionProvider | None, tenant: str, connector: str
) -> list[dict[str, str]]:
    if provider is None:
        return []
    try:
        return await provider(tenant, connector)
    except Exception:  # pragma: no cover - discovery is best-effort telemetry
        return []


def _hint(tool_name: str, connections: list[dict[str, str]]) -> str:
    if len(connections) > 1:
        return (
            f"Call tools/call with name={tool_name} and a 'connection' handle "
            "(this connector exposes more than one connection)."
        )
    if len(connections) == 1:
        return f"Call tools/call with name={tool_name} (single connection; no handle needed)."
    return f"Call tools/call with name={tool_name}."


async def capabilities_discover(
    *,
    catalog: ToolCatalog,
    tenant: str,
    query: str,
    limit: int = 5,
    connection_provider: ConnectionProvider | None = None,
) -> dict[str, Any]:
    """Rank the tenant's exposed tools against ``query`` (v1 lexical)."""
    query_tokens = _tokenize(query)
    scored: list[tuple[float, ExposedCapability]] = []
    for entry in catalog.list_for_tenant(tenant):
        s = _score(query_tokens, entry)
        if s > 0.0:
            scored.append((s, entry))
    # Highest score first; break ties on tool name for determinism.
    scored.sort(key=lambda t: (-t[0], t[1].tool_name()))

    matches: list[dict[str, Any]] = []
    for s, entry in scored[: max(1, limit)]:
        connections = await _connections_for(
            connection_provider, tenant, entry.connector
        )
        matches.append(
            {
                "tool": entry.tool_name(),
                "title": entry.title,
                "score": round(s, 3),
                "connector": entry.connector,
                "connections": connections,
                "hint": _hint(entry.tool_name(), connections),
            }
        )
    return {"matches": matches}


async def capability_details(
    *,
    catalog: ToolCatalog,
    tenant: str,
    tools: list[str],
    connection_provider: ConnectionProvider | None = None,
) -> dict[str, Any]:
    """Return full input schemas + ``connection_required`` per §2.4.

    A handle is *required* when more than one connection is exposed for the
    tool's connector; optional when exactly one; the tool is simply omitted
    when it isn't exposed to this tenant (never an existence oracle).
    """
    out: list[dict[str, Any]] = []
    for name in tools:
        entry = catalog.find(tenant=tenant, tool_name=name)
        if entry is None:
            continue
        connections = await _connections_for(
            connection_provider, tenant, entry.connector
        )
        required = len(connections) > 1
        schema: dict[str, Any] = dict(entry.input_schema or {"type": "object"})
        # Advertise the routing `connection` property with the tenant's valid
        # handles (§2.5) so the agent can fill it without guessing.
        if connections:
            props = dict(schema.get("properties") or {})
            props["connection"] = {
                "type": "string",
                "description": "Connection handle (which account/bucket to use).",
                "enum": [c["handle"] for c in connections if c.get("handle")],
            }
            schema["properties"] = props
        out.append(
            {
                "tool": entry.tool_name(),
                "title": entry.title,
                "description": entry.description,
                "inputSchema": schema,
                "connection_required": required,
                "connections": connections,
            }
        )
    return {"tools": out}


__all__ = [
    "DETAILS_TOOL",
    "DISCOVER_TOOL",
    "SIDEKICK_CONNECTOR",
    "ConnectionProvider",
    "capabilities_discover",
    "capability_details",
    "is_sidekick_tool",
    "sidekick_tools",
]
