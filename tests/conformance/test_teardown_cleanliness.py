"""Teardown-cleanliness conformance test.

Platform guarantee: ``teardown(config)`` must be safe to call more than
once. The runtime may re-invoke teardown during connection
decommissioning (network flakes, partial rollouts), and any connector
that raises on a second call blocks the pipeline.

The test drives ``teardown()`` twice on the same instance with the
same config and asserts:

- Neither call raises.
- Both return ``None`` (the contract's declared return type).
"""

from __future__ import annotations

from tests.conformance.conftest import ConformanceTarget


async def test_teardown_is_idempotent(conformance_target: ConformanceTarget) -> None:
    plugin = conformance_target.plugin_cls()
    config = conformance_target.build_config()

    r1 = await plugin.teardown(config)
    r2 = await plugin.teardown(config)

    assert r1 is None, "teardown() must return None per the ConnectorPlugin contract"
    assert r2 is None, (
        "teardown() must return None on the second call; a non-None return "
        "on retry is a contract violation"
    )


async def test_teardown_survives_validate_failure(
    conformance_target: ConformanceTarget,
) -> None:
    """If the fixture supplies an invalid config, teardown must still work.

    Real-world scenario: the runtime is decommissioning a connection
    whose secret was rotated out from under it. ``validate()`` may now
    reject the config, but ``teardown()`` still has to release remote
    resources cleanly. The runtime therefore invokes teardown even when
    validate would fail.
    """
    invalid = conformance_target.build_invalid_config()
    if invalid is None:
        return

    plugin = conformance_target.plugin_cls()
    # Must not raise \u2014 the whole point of teardown is decommissioning.
    result = await plugin.teardown(invalid)
    assert result is None
