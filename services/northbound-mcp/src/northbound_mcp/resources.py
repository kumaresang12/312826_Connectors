"""MCP resources & prompts (Phase 8, slice 8.6).

MCP servers surface three kinds of things:

- **Tools** — invocable capabilities (already wired via ``ExposedCapability``).
- **Resources** — read-only, URI-addressable data. We expose two kinds:
  - ``cf://schema/<connector>/<capability>`` — the tool's ``inputSchema``
    verbatim so a client can prefetch it without a round-trip through
    ``tools/list``.
  - ``cf://run/<run_id>`` — the recorded run log for a prior run (as
    JSON), backed by a pluggable :class:`RunLogStore`.
- **Prompts** — templated workflow starters. Ship a small curated set
  the requirements doc names ("list unpaid invoices", "diff Salesforce
  vs Postgres", "replay DLQ for connector").

The registry is deliberately in-process and reads from the catalog on
demand — MCP clients pay by uri lookup, not by cardinality, so no index
is required for the sizes we support (thousands of capabilities per
tenant at most).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from northbound_mcp.catalog import ExposedCapability, ToolCatalog


# ---------------------------------------------------------------------------
# Run-log store
# ---------------------------------------------------------------------------


@runtime_checkable
class RunLogStore(Protocol):
    """Fetch a run's recorded log by run id, scoped to a tenant.

    Returns ``None`` when the run doesn't exist or belongs to a
    different tenant. Implementations are expected to enforce their
    own tenant isolation; the MCP layer additionally verifies the
    tenant argument matches the caller.
    """

    async def get_run_log(
        self, *, tenant: str, run_id: str
    ) -> dict[str, Any] | None: ...


@dataclass(slots=True)
class InMemoryRunLogStore:
    """Test/dev run-log store.

    ``logs`` is keyed by ``(tenant, run_id)`` so a fixture can plant a
    handful of entries and assert the MCP layer surfaces them.
    """

    logs: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)

    async def get_run_log(
        self, *, tenant: str, run_id: str
    ) -> dict[str, Any] | None:
        return self.logs.get((tenant, run_id))


# ---------------------------------------------------------------------------
# Resources
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MCPResource:
    """One resource entry as seen by ``resources/list``.

    MCP's resource shape is ``{"uri", "name", "description", "mimeType"}``.
    We keep fields explicit so the serialiser can add optional metadata
    later without touching call sites.
    """

    uri: str
    name: str
    description: str
    mime_type: str = "application/json"

    def to_wire(self) -> dict[str, str]:
        return {
            "uri": self.uri,
            "name": self.name,
            "description": self.description,
            "mimeType": self.mime_type,
        }


def _schema_uri(entry: ExposedCapability) -> str:
    """Return the canonical schema URI for a catalog entry."""
    return f"cf://schema/{entry.connector}/{entry.capability}"


def resources_for_tenant(
    catalog: ToolCatalog, tenant: str
) -> tuple[MCPResource, ...]:
    """Every ``cf://schema/...`` resource visible to ``tenant``."""
    out: list[MCPResource] = []
    for entry in catalog.list_for_tenant(tenant):
        out.append(
            MCPResource(
                uri=_schema_uri(entry),
                name=f"{entry.title} — input schema",
                description=(
                    f"JSON-Schema for {entry.connector}__{entry.capability}."
                ),
            )
        )
    return tuple(out)


def read_resource(
    *,
    catalog: ToolCatalog,
    tenant: str,
    uri: str,
) -> dict[str, Any] | None:
    """Resolve a ``cf://schema/...`` URI. Returns None for other schemes.

    Run-log URIs (``cf://run/...``) are handled by a separate coroutine
    because they require an async store round-trip.
    """
    if not uri.startswith("cf://schema/"):
        return None
    path = uri[len("cf://schema/") :]
    parts = path.split("/", 1)
    if len(parts) != 2:
        return None
    connector, capability = parts
    for entry in catalog.list_for_tenant(tenant):
        if entry.connector == connector and entry.capability == capability:
            return {
                "uri": uri,
                "mimeType": "application/schema+json",
                "text": json.dumps(entry.input_schema or {"type": "object"}),
            }
    return None


async def read_run_log(
    *,
    store: RunLogStore | None,
    tenant: str,
    uri: str,
) -> dict[str, Any] | None:
    """Resolve a ``cf://run/<run_id>`` URI against the run-log store."""
    if store is None or not uri.startswith("cf://run/"):
        return None
    run_id = uri[len("cf://run/") :]
    if not run_id:
        return None
    log = await store.get_run_log(tenant=tenant, run_id=run_id)
    if log is None:
        return None
    return {
        "uri": uri,
        "mimeType": "application/json",
        "text": json.dumps(log),
    }


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MCPPrompt:
    """A curated prompt template.

    MCP's prompt shape has ``name``, ``description``, ``arguments`` (a
    list of ``{"name", "description", "required"}``) and, for
    ``prompts/get``, ``messages`` — an ordered list of role/content
    pairs the client can plug straight into an LLM turn.
    """

    name: str
    description: str
    arguments: tuple[dict[str, Any], ...] = ()
    messages: tuple[dict[str, Any], ...] = ()

    def to_list_wire(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "arguments": list(self.arguments),
        }

    def to_get_wire(self, *, filled_messages: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "description": self.description,
            "messages": filled_messages,
        }


def _msg(role: str, text: str) -> dict[str, Any]:
    return {"role": role, "content": {"type": "text", "text": text}}


# Three curated starters the requirements doc names as sample flows.
DEFAULT_PROMPTS: tuple[MCPPrompt, ...] = (
    MCPPrompt(
        name="list-unpaid-invoices",
        description=(
            "Fetch open invoices from the finance system and summarise them."
        ),
        arguments=(
            {
                "name": "since",
                "description": "ISO-8601 timestamp for the lower bound.",
                "required": False,
            },
        ),
        messages=(
            _msg(
                "user",
                (
                    "Use the tenant's finance connector to list unpaid "
                    "invoices{since_clause}. Summarise the top 10 by amount "
                    "outstanding, with customer and due date."
                ),
            ),
        ),
    ),
    MCPPrompt(
        name="diff-salesforce-vs-postgres",
        description=(
            "Compare Salesforce orders against the Postgres warehouse and "
            "flag drift."
        ),
        arguments=(
            {
                "name": "since",
                "description": "Only compare records modified after this ISO-8601 timestamp.",
                "required": True,
            },
        ),
        messages=(
            _msg(
                "user",
                (
                    "Pull orders from Salesforce and from the Postgres "
                    "warehouse since {since}. Report any records where the "
                    "amount, status, or customer differ, and note which "
                    "system is authoritative for each field."
                ),
            ),
        ),
    ),
    MCPPrompt(
        name="replay-dlq-for-connector",
        description=(
            "Inspect the DLQ for a connector and replay the entries that "
            "look safe."
        ),
        arguments=(
            {
                "name": "connector",
                "description": "Connector whose DLQ should be inspected.",
                "required": True,
            },
            {
                "name": "max_entries",
                "description": "Maximum number of DLQ entries to replay.",
                "required": False,
            },
        ),
        messages=(
            _msg(
                "user",
                (
                    "Read the DLQ for {connector}. For each entry, classify "
                    "the failure as retryable or terminal. Replay at most "
                    "{max_entries} retryable entries and summarise the "
                    "outcome."
                ),
            ),
        ),
    ),
)


def prompts_catalog() -> tuple[MCPPrompt, ...]:
    """Return the curated prompt list.

    Kept as a function (not a module-level constant) so a future
    tenant-scoped registry can slot in without changing call sites.
    """
    return DEFAULT_PROMPTS


def fill_prompt(prompt: MCPPrompt, arguments: dict[str, Any]) -> list[dict[str, Any]]:
    """Return ``prompt.messages`` with ``{name}`` placeholders filled.

    Rules:

    - Missing optional arguments become the empty string.
    - Missing required arguments raise ``KeyError``.
    - The ``since_clause`` placeholder in the invoices prompt is a
      derived slot: it renders as `` since {since}`` when a ``since``
      argument is provided, else the empty string.
    """
    required_names = {a["name"] for a in prompt.arguments if a.get("required")}
    missing = required_names - set(arguments)
    if missing:
        raise KeyError(sorted(missing))
    subs: dict[str, str] = {a["name"]: "" for a in prompt.arguments}
    subs.update({k: str(v) for k, v in arguments.items()})
    since = subs.get("since", "")
    subs["since_clause"] = f" since {since}" if since else ""
    filled: list[dict[str, Any]] = []
    for m in prompt.messages:
        content = m["content"]
        text = content["text"].format(**subs) if content.get("type") == "text" else content
        filled.append(
            {
                "role": m["role"],
                "content": {"type": "text", "text": text},
            }
        )
    return filled


__all__ = [
    "DEFAULT_PROMPTS",
    "InMemoryRunLogStore",
    "MCPPrompt",
    "MCPResource",
    "RunLogStore",
    "fill_prompt",
    "prompts_catalog",
    "read_resource",
    "read_run_log",
    "resources_for_tenant",
]
