#!/usr/bin/env bash
# Regenerate grpc.aio + mypy stubs from proto/**.proto into
# src/cf_proto/generated/. Run from the cf-proto package root.
#
# Requires the `dev` extra: `uv sync --extra dev` at the workspace root
# will install grpcio-tools and mypy-protobuf.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$HERE"

PROTO_ROOT="proto"
OUT_ROOT="src/cf_proto/generated"

mkdir -p "$OUT_ROOT"

# Make the output a real (namespace-safe) package.
touch "$OUT_ROOT/__init__.py"

python -m grpc_tools.protoc \
    --proto_path="$PROTO_ROOT" \
    --python_out="$OUT_ROOT" \
    --grpc_python_out="$OUT_ROOT" \
    --mypy_out="$OUT_ROOT" \
    --mypy_grpc_out="$OUT_ROOT" \
    $(find "$PROTO_ROOT" -name '*.proto')

# grpc_tools writes absolute-style imports; rewrite them to be
# package-relative so `from cf_proto.generated...` works.
find "$OUT_ROOT" -name '*_pb2*.py' -exec sed -i.bak -E \
    's/^from connectors\./from cf_proto.generated.connectors./' {} \;
find "$OUT_ROOT" -name '*.bak' -delete

echo "Generated stubs into $OUT_ROOT"
