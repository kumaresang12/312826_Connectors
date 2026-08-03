"""Alembic migration round-trip test (upgrade -> downgrade -> upgrade).

Skipped when the `[sql]` extra isn't installed.
"""

from __future__ import annotations

import importlib.util
import tempfile
import uuid
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("sqlalchemy") is None
    or importlib.util.find_spec("aiosqlite") is None
    or importlib.util.find_spec("alembic") is None,
    reason="control-plane-api[sql] extra not installed",
)


# Alembic's `command.*` API is sync; call it from a plain test.
def test_alembic_upgrade_downgrade_upgrade_round_trip() -> None:
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, inspect

    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / f"cp-{uuid.uuid4().hex}.db"
        url = f"sqlite:///{db_path}"

        alembic_ini = Path(__file__).resolve().parents[1] / "alembic.ini"
        cfg = Config(str(alembic_ini))
        # env.py uses async build_engine, which needs the +aiosqlite driver.
        cfg.set_main_option(
            "sqlalchemy.url", url.replace("sqlite://", "sqlite+aiosqlite://", 1)
        )

        # Fresh DB -> head.
        command.upgrade(cfg, "head")
        engine = create_engine(url)
        try:
            tables = set(inspect(engine).get_table_names())
            assert {
                "tenants",
                "roles",
                "role_bindings",
                "packages",
                "package_versions",
                "secret_refs",
                "audit_log",
                # Phase 15 additions.
                "graduation_records",
                "ring_assignments",
                # Phase B additions (20250716_0004).
                "connector_instances",
                "runs",
                "checkpoints",
                "pats",
                "feature_flags",
                "alembic_version",
            } <= tables
            # 20250709_0002 must have landed with the new artifact columns.
            pv_cols = {c["name"] for c in inspect(engine).get_columns("package_versions")}
            assert {
                "wheel_filename",
                "wheel_size",
                "wheel_uri",
                "signature_bundle_uri",
                "signature_verified",
                "signature_verifier",
            } <= pv_cols
            # 20250715_0003 covering indexes.
            gr_ix = {i["name"] for i in inspect(engine).get_indexes("graduation_records")}
            assert "ix_graduation_records_lookup" in gr_ix
            assert "ix_graduation_records_scorecard_hash" in gr_ix
        finally:
            engine.dispose()

        # Head -> base: every app table drops (alembic_version stays).
        command.downgrade(cfg, "base")
        engine = create_engine(url)
        try:
            remaining = set(inspect(engine).get_table_names())
            assert "tenants" not in remaining
            assert "package_versions" not in remaining
            # Phase 15 tables also drop cleanly.
            assert "graduation_records" not in remaining
            assert "ring_assignments" not in remaining
            # Phase B tables also drop cleanly.
            assert "connector_instances" not in remaining
            assert "runs" not in remaining
            assert "checkpoints" not in remaining
            assert "pats" not in remaining
            assert "feature_flags" not in remaining
        finally:
            engine.dispose()

        # And back up again.
        command.upgrade(cfg, "head")
        engine = create_engine(url)
        try:
            assert "tenants" in set(inspect(engine).get_table_names())
        finally:
            engine.dispose()
