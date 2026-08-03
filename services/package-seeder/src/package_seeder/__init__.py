"""package-seeder — publish a reference connector on stack boot.

The public surface is intentionally small: `run_seed()` performs the
full sequence against a caller-supplied `httpx.AsyncClient`, and
`Settings` reads the environment. `__main__` wires them together.
"""

from package_seeder.seeder import (
    SeedOutcome,
    SeedResult,
    build_seed_manifest,
    run_seed,
)
from package_seeder.settings import Settings

__all__ = [
    "SeedOutcome",
    "SeedResult",
    "Settings",
    "build_seed_manifest",
    "run_seed",
]
