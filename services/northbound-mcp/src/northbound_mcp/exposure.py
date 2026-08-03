"""Manifest-driven MCP exposure: which capabilities become tools.

The catalog used to be hand-written Python — one function per connector
spelling out every tool's title, description, and JSON-Schema. That does
not scale past a couple of connectors, and worse, it duplicates metadata
the connector manifest already declares, so the two drift silently.

This module keeps the *decision* explicit and moves the *description* to
the manifest:

- **The operator names what is exposed.** ``CF_MCP_EXPOSURE`` lists
  ``(connector, tenant, connections, capabilities)`` rules. Nothing is
  exposed without being named, so MCP stays zero-exposure by default.
- **The manifest supplies the metadata.** Title and description come from
  the published connector version, so a connector that renames or
  re-documents a capability updates its tool automatically, and a rule
  naming a capability that no longer exists is dropped with a warning
  instead of advertising a tool that cannot run.

Why the allowlist is capability-level and not connector-level
-------------------------------------------------------------

``Capability.classification`` would be the natural safety filter — READ
is auto-gated, WRITE and ACTION need approval. But it is optional and
defaults to ``None``, and today exactly one capability across the whole
catalog sets it. Treating ``None`` as read (which the policy plane does)
would mean a connector-level "expose everything" rule silently handing an
LLM ``firewall`` rule updates and ``email-smtp`` sends. So exposure is
enumerated per capability, and classification is used only to *reject*,
never to admit.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from cf_core._base import CFModel
from pydantic import Field, field_validator

from northbound_mcp.catalog import ExposedCapability, ToolCatalog

#: Modes that cannot be driven by a synchronous ``tools/call``. A webhook
#: capability is pushed *to* the platform and a stream runs unbounded;
#: neither has a request/response shape an agent can await.
UNSAFE_MODES = frozenset({"webhook", "stream"})

#: Classifications that must never be reachable from an LLM without going
#: through the approval gates the policy plane owns. ``event`` is inbound
#: and belongs to the southbound lane, not to a tool call.
UNSAFE_CLASSIFICATIONS = frozenset({"write", "action", "event"})

#: Fallback tool input schema. Manifests declare ``input_schema_ref`` (a
#: registry pointer, usually unset) rather than an inline JSON-Schema, so
#: a manifest-derived tool is permissive unless an override supplies a
#: real schema. The capability description still tells the model which
#: arguments exist.
PERMISSIVE_SCHEMA: dict[str, object] = {"type": "object"}


@dataclass(frozen=True, slots=True)
class ManifestCapability:
    """One capability as published in a connector version manifest."""

    name: str
    display_name: str
    description: str
    mode: str
    classification: str | None = None


@dataclass(frozen=True, slots=True)
class ManifestVersion:
    """The published version a connector's tools are built from."""

    version: str
    capabilities: tuple[ManifestCapability, ...]


class ExposureRule(CFModel):
    """One operator decision: expose these capabilities, for this tenant."""

    connector: str = Field(..., pattern=r"^[a-z][a-z0-9_\-]{1,62}[a-z0-9]$")
    tenant: str = Field(..., pattern=r"^[a-z0-9][a-z0-9\-]{0,62}[a-z0-9]$")

    #: Connection name, or a comma-list when more than one is exposed and
    #: the agent selects between them with a ``connection`` handle. Same
    #: shape the dispatcher's whitelist map already expects.
    connections: str = Field(..., min_length=1)

    #: Capability names to expose. Required and non-empty: a wildcard
    #: would admit unclassified write and action capabilities, which is
    #: the failure mode this whole module exists to prevent.
    capabilities: tuple[str, ...] = Field(..., min_length=1)

    @field_validator("capabilities", mode="before")
    @classmethod
    def _reject_blank_names(cls, value: object) -> object:
        if isinstance(value, str):
            raise ValueError("capabilities must be a list of names, not a string")
        return value


def parse_exposure(raw: str) -> tuple[ExposureRule, ...]:
    """Parse the ``CF_MCP_EXPOSURE`` JSON document.

    Empty / blank ⇒ no rules, which means no tools. Malformed JSON raises:
    a typo in an exposure policy should stop the process, not quietly
    publish a smaller catalog than the operator believes is live.
    """
    if not raw.strip():
        return ()
    payload = json.loads(raw)
    if not isinstance(payload, list):
        raise ValueError("CF_MCP_EXPOSURE must be a JSON array of exposure rules")
    return tuple(ExposureRule.model_validate(item) for item in payload)


def rejection_reason(capability: ManifestCapability) -> str | None:
    """Why this capability must not become a tool, or ``None`` if it may.

    Applied even to explicitly named capabilities: the allowlist says what
    the operator *wants*, this says what the platform *permits*. A rule
    naming a destructive capability is a mistake worth failing loudly on
    rather than honouring.
    """
    if capability.mode in UNSAFE_MODES:
        return f"mode {capability.mode!r} is not invocable as an MCP tool"
    classification = (capability.classification or "").lower()
    if classification in UNSAFE_CLASSIFICATIONS:
        return (
            f"classification {classification!r} requires an approval gate; "
            "MCP exposure is read-only"
        )
    return None


def build_entries(
    *,
    rules: Sequence[ExposureRule],
    manifests: Mapping[str, ManifestVersion],
    schema_overrides: Mapping[tuple[str, str], dict[str, object]] | None = None,
    on_warning: Callable[[str], None] | None = None,
) -> tuple[ExposedCapability, ...]:
    """Turn exposure rules plus manifests into catalog entries.

    Anything unresolvable is skipped with a warning rather than raised:
    a connector that has not been published yet, or a capability dropped
    in a new version, should cost that one tool — not the whole server's
    ability to boot.
    """
    overrides = schema_overrides or {}
    warn = on_warning or (lambda _message: None)
    entries: list[ExposedCapability] = []

    for rule in rules:
        manifest = manifests.get(rule.connector)
        if manifest is None:
            warn(
                f"exposure rule for {rule.connector!r} skipped: no published "
                "version found in the package registry"
            )
            continue
        by_name = {c.name: c for c in manifest.capabilities}

        for name in rule.capabilities:
            capability = by_name.get(name)
            if capability is None:
                warn(
                    f"{rule.connector}__{name} skipped: not present in "
                    f"{rule.connector} {manifest.version}"
                )
                continue
            reason = rejection_reason(capability)
            if reason is not None:
                warn(f"{rule.connector}__{name} skipped: {reason}")
                continue
            entries.append(
                ExposedCapability(
                    tenant=rule.tenant,
                    connector=rule.connector,
                    connector_version=manifest.version,
                    capability=capability.name,
                    title=capability.display_name,
                    description=capability.description,
                    input_schema=dict(
                        overrides.get((rule.connector, capability.name), PERMISSIVE_SCHEMA)
                    ),
                )
            )

    return tuple(entries)


def build_catalog_from_rules(
    *,
    rules: Sequence[ExposureRule],
    manifests: Mapping[str, ManifestVersion],
    schema_overrides: Mapping[tuple[str, str], dict[str, object]] | None = None,
    on_warning: Callable[[str], None] | None = None,
) -> ToolCatalog:
    """Convenience wrapper returning a :class:`ToolCatalog`."""
    return ToolCatalog(
        entries=build_entries(
            rules=rules,
            manifests=manifests,
            schema_overrides=schema_overrides,
            on_warning=on_warning,
        )
    )


def connection_map(rules: Sequence[ExposureRule]) -> dict[tuple[str, str], str]:
    """The dispatcher's ``(tenant, connector) -> connection names`` map.

    Derived from the same rules that built the catalog so the two cannot
    disagree — a tool that is listable is a tool that is dispatchable.
    """
    return {(rule.tenant, rule.connector): rule.connections for rule in rules}


__all__ = [
    "PERMISSIVE_SCHEMA",
    "UNSAFE_CLASSIFICATIONS",
    "UNSAFE_MODES",
    "ExposureRule",
    "ManifestCapability",
    "ManifestVersion",
    "build_catalog_from_rules",
    "build_entries",
    "connection_map",
    "parse_exposure",
    "rejection_reason",
]
