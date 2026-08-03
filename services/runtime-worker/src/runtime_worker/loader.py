"""Plugin loader \u2014 discovers connectors via Python entry points.

Connector wheels advertise themselves by declaring an entry point in
the ``connector_framework.plugins`` group, pointing at their
``ConnectorPlugin`` subclass::

    [project.entry-points."connector_framework.plugins"]
    salesforce = "cf_connector_salesforce:SalesforcePlugin"

At worker start we call :meth:`PluginLoader.discover` once to build
the ``name \u2192 class`` map. Subsequent lookups are O(1) and do NOT
re-scan installed packages \u2014 adding a connector requires (re)deploying
the worker with the new wheel installed, which is the intended
operational boundary (ADR-0006).

The loader validates each entry point eagerly so a malformed wheel is
loud at boot instead of silent at first invocation.
"""

from __future__ import annotations

import importlib.metadata as im
from typing import cast

from cf_sdk import ConnectorPlugin

ENTRY_POINT_GROUP = "connector_framework.plugins"


class PluginLoadError(Exception):
    """Raised when a plugin cannot be loaded or fails validation."""


class PluginLoader:
    """Discovers and instantiates connector plugins from entry points.

    The loader is deliberately synchronous: discovery happens once at
    worker boot, and the returned classes are instantiated on demand
    (each ``Executor.run_once`` gets a fresh plugin instance to keep
    per-run state isolated).
    """

    __slots__ = ("_plugins",)

    def __init__(self) -> None:
        self._plugins: dict[str, type[ConnectorPlugin]] = {}

    @property
    def names(self) -> tuple[str, ...]:
        """Sorted tuple of discovered plugin names."""
        return tuple(sorted(self._plugins))

    def discover(
        self,
        *,
        entry_points: im.EntryPoints | None = None,
    ) -> tuple[str, ...]:
        """Populate the registry from installed entry points.

        Passing ``entry_points`` explicitly is the injection point for
        tests \u2014 they build a fake ``EntryPoints`` collection so the
        loader can be exercised without installing real wheels.
        """
        eps = (
            entry_points
            if entry_points is not None
            else im.entry_points(group=ENTRY_POINT_GROUP)
        )
        loaded: dict[str, type[ConnectorPlugin]] = {}
        for ep in eps:
            cls = self._resolve(ep)
            if ep.name in loaded:
                raise PluginLoadError(
                    f"duplicate plugin entry point name: {ep.name!r}"
                )
            loaded[ep.name] = cls
        self._plugins = loaded
        return self.names

    def register(self, name: str, plugin_cls: type[ConnectorPlugin]) -> None:
        """Register a plugin explicitly. Useful for tests and dry-runs.

        Rejects re-registration of an existing name to keep the
        registry authoritative \u2014 removing/replacing a plugin is an
        explicit operation via :meth:`unregister`.
        """
        self._validate_class(name, plugin_cls)
        if name in self._plugins:
            raise PluginLoadError(f"plugin {name!r} already registered")
        self._plugins[name] = plugin_cls

    def unregister(self, name: str) -> None:
        self._plugins.pop(name, None)

    def get(self, name: str) -> type[ConnectorPlugin]:
        """Return the plugin class for ``name`` or raise ``KeyError``."""
        try:
            return self._plugins[name]
        except KeyError as exc:
            raise KeyError(f"unknown connector plugin: {name!r}") from exc

    def instantiate(self, name: str) -> ConnectorPlugin:
        """Construct a fresh plugin instance.

        Each run gets its own instance so in-memory plugin state cannot
        leak across tenants or attempts.
        """
        return self.get(name)()

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _resolve(self, ep: im.EntryPoint) -> type[ConnectorPlugin]:
        try:
            obj = ep.load()
        except Exception as exc:
            raise PluginLoadError(
                f"failed to import plugin {ep.name!r} from {ep.value!r}: {exc}"
            ) from exc
        if not isinstance(obj, type):
            raise PluginLoadError(
                f"entry point {ep.name!r} did not resolve to a class (got {type(obj).__name__})"
            )
        self._validate_class(ep.name, cast("type[ConnectorPlugin]", obj))
        return cast("type[ConnectorPlugin]", obj)

    @staticmethod
    def _validate_class(name: str, plugin_cls: type[ConnectorPlugin]) -> None:
        if not (isinstance(plugin_cls, type) and issubclass(plugin_cls, ConnectorPlugin)):
            raise PluginLoadError(
                f"plugin {name!r} must subclass cf_sdk.ConnectorPlugin (got {plugin_cls!r})"
            )
        # Reject classes that still have abstract methods \u2014 the wheel
        # forgot to implement part of the contract.
        missing: frozenset[str] = getattr(plugin_cls, "__abstractmethods__", frozenset())
        if missing:
            raise PluginLoadError(
                f"plugin {name!r} is abstract; missing methods: {sorted(missing)}"
            )


__all__ = ["ENTRY_POINT_GROUP", "PluginLoadError", "PluginLoader"]