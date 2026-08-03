"""Contract-shape conformance test.

Pins the *structural* half of the canonical runtime contract (ADR-0004).
Every conforming connector must:

- Inherit ``cf_sdk.ConnectorPlugin`` (transitively is fine).
- Implement all five REQUIRED lifecycle methods concretely; the four
  DEFAULTED methods may be overridden but do not have to be.
- Return a valid ``ConnectorPackage`` from ``spec()`` whose capabilities
  are uniquely named.

Behavioural conformance lives in the other four test modules.
"""

from __future__ import annotations

import inspect

from cf_core import ConnectorPackage
from cf_sdk import ConnectorPlugin

from tests.conformance.conftest import ConformanceTarget

REQUIRED_METHODS = frozenset(
    {"spec", "validate", "discover", "plan", "execute", "checkpoint"}
)
DEFAULTED_METHODS = frozenset({"health", "upgrade", "teardown"})


def test_inherits_connector_plugin(conformance_target: ConformanceTarget) -> None:
    assert issubclass(conformance_target.plugin_cls, ConnectorPlugin)


def test_has_all_nine_methods(conformance_target: ConformanceTarget) -> None:
    attrs = set(dir(conformance_target.plugin_cls))
    missing = (REQUIRED_METHODS | DEFAULTED_METHODS) - attrs
    assert not missing, f"connector is missing required methods: {sorted(missing)}"


def test_required_methods_are_concrete(conformance_target: ConformanceTarget) -> None:
    # Nothing in REQUIRED_METHODS may still be abstract on the concrete
    # class \u2014 that's the whole point of "conformance".
    abstracts = set(getattr(conformance_target.plugin_cls, "__abstractmethods__", set()))
    leaked = REQUIRED_METHODS & abstracts
    assert not leaked, f"required methods are still abstract: {sorted(leaked)}"


def test_execute_is_async_callable(conformance_target: ConformanceTarget) -> None:
    fn = conformance_target.plugin_cls.execute
    # ``execute`` is declared as returning an ``AsyncIterator`` and is
    # implemented as an async generator; ``iscoroutinefunction`` will
    # not report True on async generators, so use ``isasyncgenfunction``.
    assert inspect.isasyncgenfunction(fn) or inspect.iscoroutinefunction(fn), (
        "execute() must be an async generator or coroutine"
    )


async def test_spec_returns_valid_connector_package(
    conformance_target: ConformanceTarget,
) -> None:
    plugin = conformance_target.plugin_cls()
    pkg = await plugin.spec()
    assert isinstance(pkg, ConnectorPackage)
    # At least one capability declared.
    assert len(pkg.capabilities) >= 1
    # Capability names are unique within the package.
    names = [c.name for c in pkg.capabilities]
    assert len(names) == len(set(names)), (
        f"duplicate capability names: {names}"
    )


async def test_declared_capability_is_present(
    conformance_target: ConformanceTarget,
) -> None:
    # The capability the fixture asks us to exercise must actually be
    # declared by ``spec()``. Otherwise later behavioural tests would
    # exercise a non-existent capability.
    plugin = conformance_target.plugin_cls()
    pkg = await plugin.spec()
    declared = {c.name for c in pkg.capabilities}
    assert conformance_target.capability in declared, (
        f"target capability {conformance_target.capability!r} "
        f"not in declared {sorted(declared)}"
    )
