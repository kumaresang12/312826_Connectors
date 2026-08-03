"""Loader unit tests \u2014 discovery, validation, registration."""

from __future__ import annotations

import importlib.metadata as im

import pytest
from _plugins import EchoPlugin, TerminalPlugin
from cf_sdk import ConnectorPlugin
from runtime_worker import PluginLoader
from runtime_worker.loader import ENTRY_POINT_GROUP, PluginLoadError

# ---------------------------------------------------------------------------
# register / get / instantiate
# ---------------------------------------------------------------------------


def test_register_and_get_returns_class() -> None:
    loader = PluginLoader()
    loader.register("echo", EchoPlugin)
    assert loader.get("echo") is EchoPlugin
    assert "echo" in loader.names


def test_get_raises_key_error_for_unknown_name() -> None:
    loader = PluginLoader()
    with pytest.raises(KeyError):
        loader.get("nope")


def test_instantiate_returns_plugin_instance() -> None:
    loader = PluginLoader()
    loader.register("echo", EchoPlugin)
    instance = loader.instantiate("echo")
    assert isinstance(instance, EchoPlugin)
    assert isinstance(instance, ConnectorPlugin)


def test_register_rejects_duplicate_name() -> None:
    loader = PluginLoader()
    loader.register("echo", EchoPlugin)
    with pytest.raises(PluginLoadError):
        loader.register("echo", TerminalPlugin)


def test_register_rejects_non_subclass() -> None:
    loader = PluginLoader()

    class NotAPlugin:
        pass

    with pytest.raises(PluginLoadError):
        loader.register("nope", NotAPlugin)  # type: ignore[arg-type]


def test_register_rejects_abstract_plugin() -> None:
    loader = PluginLoader()

    class HalfBaked(ConnectorPlugin):
        # Missing every required method \u2014 stays abstract.
        pass

    with pytest.raises(PluginLoadError):
        loader.register("half", HalfBaked)


def test_unregister_is_idempotent() -> None:
    loader = PluginLoader()
    loader.register("echo", EchoPlugin)
    loader.unregister("echo")
    loader.unregister("echo")  # noop, no error
    assert "echo" not in loader.names


# ---------------------------------------------------------------------------
# discover() via a fake EntryPoints collection
# ---------------------------------------------------------------------------


def _fake_entry_points(mapping: dict[str, type[ConnectorPlugin]]) -> im.EntryPoints:
    """Build a real ``EntryPoints`` object whose ``.load()`` returns each class.

    We don't have installed wheels in the test environment, so we
    monkey-load the entry points via `importlib.metadata.EntryPoint`
    tuples and override `.load()` for the test's duration by wrapping.
    """
    eps = []
    for name, cls in mapping.items():
        ep = im.EntryPoint(
            name=name,
            value=f"{cls.__module__}:{cls.__qualname__}",
            group=ENTRY_POINT_GROUP,
        )
        eps.append(ep)
    return im.EntryPoints(eps)


def test_discover_loads_from_entry_points() -> None:
    loader = PluginLoader()
    eps = _fake_entry_points({"echo": EchoPlugin, "terminal": TerminalPlugin})
    names = loader.discover(entry_points=eps)
    assert set(names) == {"echo", "terminal"}
    assert loader.get("echo") is EchoPlugin


def test_discover_rejects_duplicate_names() -> None:
    loader = PluginLoader()
    # Two entry points with the same name is malformed \u2014 the loader
    # rejects it rather than silently keeping one.
    eps = im.EntryPoints(
        [
            im.EntryPoint(
                name="echo",
                value=f"{EchoPlugin.__module__}:{EchoPlugin.__qualname__}",
                group=ENTRY_POINT_GROUP,
            ),
            im.EntryPoint(
                name="echo",
                value=f"{TerminalPlugin.__module__}:{TerminalPlugin.__qualname__}",
                group=ENTRY_POINT_GROUP,
            ),
        ]
    )
    with pytest.raises(PluginLoadError):
        loader.discover(entry_points=eps)


def test_discover_surfaces_bad_import_as_plugin_load_error() -> None:
    loader = PluginLoader()
    eps = im.EntryPoints(
        [
            im.EntryPoint(
                name="broken",
                value="does_not_exist_module:MissingPlugin",
                group=ENTRY_POINT_GROUP,
            )
        ]
    )
    with pytest.raises(PluginLoadError):
        loader.discover(entry_points=eps)


def test_discover_rejects_non_class_entry_point() -> None:
    # A module-level constant instead of a class \u2014 loader must reject it.
    import _plugins

    _plugins._NOT_A_CLASS = 42  # type: ignore[attr-defined]
    eps = im.EntryPoints(
        [
            im.EntryPoint(
                name="bad",
                value="_plugins:_NOT_A_CLASS",
                group=ENTRY_POINT_GROUP,
            )
        ]
    )
    loader = PluginLoader()
    with pytest.raises(PluginLoadError):
        loader.discover(entry_points=eps)