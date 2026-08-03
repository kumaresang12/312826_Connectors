# cf-proto

Protocol buffer definitions and generated `grpc.aio` stubs for the
connector runtime plane.

## Layout

```
proto/connectors/runtime/v1/runtime.proto   # source of truth
src/cf_proto/generated/                     # generated (gitignored)
scripts/generate.sh                         # runs protoc + mypy-protobuf
```

## Regenerating stubs

```bash
uv run --extra dev bash scripts/generate.sh
```

The generated files are excluded from `git` and from `mypy` (they are
protobuf-generated and don't play nicely with strict mode), but they
ARE bundled into the built wheel.

## Versioning

The wire package is `connectors.runtime.v1`. Any breaking change goes to
`v2` — never edit `v1` incompatibly.
