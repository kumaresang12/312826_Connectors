"""End-to-end smoke: every service's ``python -m <module> --check`` exits 0.

The shared Docker image healthcheck uses this exact flag on every
service. If any service's composition root regresses (broken import,
missing collaborator, mistyped settings), the container would fail
its healthcheck. This test catches that in the workspace's normal
pytest run — before an image is even built.

Kept as a single parameterised test so adding a new service is a
one-line change to ``SERVICES`` below.
"""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable


# module name (importable, underscored) -> human label for parametrize id.
SERVICES: list[tuple[str, str]] = [
    ("control_plane_api", "control-plane-api"),
    ("northbound_events", "northbound-events"),
    ("northbound_webhooks", "northbound-webhooks"),
    ("northbound_mcp", "northbound-mcp"),
    ("approvals", "approvals"),
    ("policy_plane", "policy-plane"),
    ("dlp", "dlp"),
    ("dlq_replay", "dlq-replay"),
    ("schema_registry_proxy", "schema-registry-proxy"),
    ("runtime_worker", "runtime-worker"),
    ("scheduler", "scheduler"),
    ("northbound_rest", "northbound-rest"),
    ("package_seeder", "package-seeder"),
]


def _load_main(module_name: str) -> Callable[..., int]:
    """Import ``<module_name>.__main__`` and return its ``main`` callable."""
    mod = import_module(f"{module_name}.__main__")
    assert hasattr(mod, "main"), (
        f"{module_name}.__main__ must expose a top-level ``main`` function"
    )
    return mod.main  # type: ignore[no-any-return]


@pytest.mark.parametrize(
    ("module_name", "label"),
    SERVICES,
    ids=[label for _, label in SERVICES],
)
def test_check_flag_exits_zero(module_name: str, label: str) -> None:
    """``python -m <module> --check`` must exit 0 without side effects.

    ``--check`` is the container healthcheck contract: build the
    composition (loading settings, running optional-import guards)
    and exit 0. Failure here means the image healthcheck would loop.
    """
    main = _load_main(module_name)
    rc = main(["--check"])
    assert rc == 0, f"{label}: --check returned {rc}"


@pytest.mark.parametrize(
    ("module_name", "label"),
    SERVICES,
    ids=[label for _, label in SERVICES],
)
def test_help_flag_exits_zero(module_name: str, label: str) -> None:
    """``--help`` must exit 0 (argparse's ``SystemExit(0)``)."""
    main = _load_main(module_name)
    with pytest.raises(SystemExit) as excinfo:
        main(["--help"])
    # argparse exits 0 on --help, non-zero on error.
    assert excinfo.value.code == 0, (
        f"{label}: --help exited with code {excinfo.value.code}"
    )