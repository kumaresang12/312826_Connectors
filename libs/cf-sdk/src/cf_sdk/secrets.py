"""Per-run secret resolver protocol and fakes.

The runtime hands connectors a `SecretResolver` inside `RunContext`.
Connectors call `resolve(secret_ref)` at the moment they need a
credential; the platform guarantees:

- Values are never logged.
- The resolver is scoped to the current run and torn down at the end.
- Backend lookups (Vault) are cached in-process for the run only —
  never persisted, never shared across runs.

The Protocol below is deliberately narrow so the runtime can swap
implementations (Vault-backed, env-var-backed, in-memory-for-tests)
without touching connector code. See ADR-0002 for the security model.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from cf_core import SecretRef


@runtime_checkable
class SecretResolver(Protocol):
    """Resolves a `SecretRef` to its plaintext value for the current run."""

    async def resolve(self, ref: SecretRef) -> str:  # pragma: no cover - protocol
        """Return the plaintext secret for ``ref``.

        Raises `KeyError` if the reference cannot be resolved. MUST NOT
        raise for well-formed refs that simply need a network round-trip
        — those are surfaced as their own SDK errors by the caller.
        """
        ...


class InMemorySecretResolver:
    """A fake resolver for tests and local runs.

    Constructed with a dict of ``{vault_uri: plaintext}`` mappings.
    Raises `KeyError` for anything not pre-registered — the same shape
    as the real Vault-backed resolver so test code can trust
    `isinstance` and `except` semantics.
    """

    __slots__ = ("_values",)

    def __init__(self, values: dict[str, str] | None = None) -> None:
        self._values: dict[str, str] = dict(values or {})

    async def resolve(self, ref: SecretRef) -> str:
        try:
            return self._values[ref.uri]
        except KeyError as exc:
            raise KeyError(f"secret not registered: {ref.uri!r}") from exc

    # Test-only helper — not part of the Protocol.
    def register(self, uri: str, value: str) -> None:
        self._values[uri] = value


__all__ = ["InMemorySecretResolver", "SecretResolver"]
