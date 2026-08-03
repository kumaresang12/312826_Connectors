"""Catalog of connector capabilities exposed as MCP tools.

The catalog is deliberately explicit: operators list the exact
``(tenant, connector, capability)`` combinations they want reachable
through MCP. Nothing is ever exposed by discovery alone — MCP is a
sharp, LLM-facing surface and defaults must be zero-exposure.
:mod:`northbound_mcp.exposure` reads the *metadata* for those entries
off the published manifest, but the decision of what to list stays with
the operator.

Phase 8 note — tool naming convention:
    The requirements doc pins tool names as ``<connector>__<tool>``
    (double underscore). The Phase 5.5 code shipped ``<connector>.<tool>``
    (dot). Both names resolve for a full deprecation cycle: ``tool_name``
    returns the primary ``__`` form, and ``alias_names`` includes the
    legacy ``.`` form so ``tools/call`` accepts either while ``tools/list``
    only advertises the primary.
"""

from __future__ import annotations

from cf_core._base import CFModel
from pydantic import Field


class ExposedCapability(CFModel):
    """One capability the operator has whitelisted for MCP."""

    tenant: str = Field(..., pattern=r"^[a-z0-9][a-z0-9\-]{0,62}[a-z0-9]$")
    connector: str = Field(..., pattern=r"^[a-z][a-z0-9_\-]{1,62}[a-z0-9]$")
    connector_version: str = Field(..., pattern=r"^\d+\.\d+\.\d+([-+].+)?$")
    capability: str = Field(..., pattern=r"^[a-z][a-z0-9_]{1,62}[a-z0-9]$")

    # Human-readable metadata surfaced through ``tools/list``.
    title: str = Field(..., min_length=1, max_length=120)
    description: str = Field(..., min_length=1, max_length=2000)

    # JSON-Schema for the tool's input. Kept as a dict rather than a
    # nested model so the operator can point it at a schema-registry
    # document verbatim.
    input_schema: dict[str, object] = Field(default_factory=dict)

    def tool_name(self) -> str:
        """Primary MCP tool name: ``{connector}__{capability}``.

        The double-underscore convention is what the requirements doc
        pins as the wire form so agent tool registries can round-trip
        connector-scoped names through systems that reject ``.``.
        """
        return f"{self.connector}__{self.capability}"

    def legacy_tool_name(self) -> str:
        """Legacy Phase 5.5 name using ``.`` as the separator.

        Emitted as an alias so an existing agent that hard-coded the
        ``.`` form keeps working through the deprecation cycle. Never
        surfaced by ``tools/list``.
        """
        return f"{self.connector}.{self.capability}"

    def alias_names(self) -> tuple[str, ...]:
        """Every wire name that resolves to this capability.

        Order is (primary, legacy). Callers should prefer
        :meth:`tool_name`; ``find`` accepts anything in this tuple.
        """
        return (self.tool_name(), self.legacy_tool_name())


class ToolCatalog(CFModel):
    """Whitelist of MCP-exposed capabilities.

    Uniqueness key is ``(tenant, tool_name)`` — the same connector can
    be exposed under multiple tenants with different configs, and each
    combination is a distinct tool.
    """

    entries: tuple[ExposedCapability, ...] = Field(default_factory=tuple)

    def find(
        self, *, tenant: str, tool_name: str
    ) -> ExposedCapability | None:
        """Resolve a tool name (primary or legacy alias) to a catalog entry.

        Both ``<connector>__<capability>`` (primary, Phase 8) and
        ``<connector>.<capability>`` (legacy, Phase 5.5) match the same
        entry; the caller does not need to know which form the agent
        used.
        """
        for e in self.entries:
            if e.tenant == tenant and tool_name in e.alias_names():
                return e
        return None

    def list_for_tenant(self, tenant: str) -> tuple[ExposedCapability, ...]:
        return tuple(e for e in self.entries if e.tenant == tenant)


__all__ = ["ExposedCapability", "ToolCatalog"]
