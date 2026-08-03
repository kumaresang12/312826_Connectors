"""cf-proto — gRPC contract for the connector runtime plane.

The generated stubs live under `cf_proto.generated.connectors.runtime.v1`
after running `scripts/generate.sh`. This top-level module intentionally
stays tiny: it exposes only the wire package version so callers can
assert compatibility without importing generated code.
"""

WIRE_PACKAGE = "connectors.runtime.v1"
__version__ = "0.1.0"

__all__ = ["WIRE_PACKAGE", "__version__"]
