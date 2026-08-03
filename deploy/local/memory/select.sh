# Resolve the Enterprise Memory backend override for the local stack.
#
# Sourced by up.sh and down.sh, which have already populated a
# `compose_files` array with the base `-f` pairs. Reads CF_MEMORY_BACKEND
# (default `cognee`) and appends the matching override, leaving
# `cf_memory_backend` set for the caller's log line.
#
#   CF_MEMORY_BACKEND=cognee   ./deploy/local/up.sh   # default
#   CF_MEMORY_BACKEND=inmemory ./deploy/local/up.sh   # no external store
#
# Adding a backend tomorrow: drop a `docker-compose.<name>.yaml` next to
# this script (running the service and overriding the ingestion worker's
# CF_INGEST_MEMORY_BACKEND) and add the matching builder to
# `ingestion.memory_backend._BUILDERS`. `inmemory` layers nothing, so the
# worker falls back to its own built-in default.
#
# shellcheck shell=bash

cf_memory_backend="${CF_MEMORY_BACKEND:-cognee}"
cf_memory_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ "$cf_memory_backend" != "inmemory" ]]; then
  cf_memory_override="$cf_memory_dir/docker-compose.$cf_memory_backend.yaml"
  if [[ ! -f "$cf_memory_override" ]]; then
    {
      echo "unknown CF_MEMORY_BACKEND '$cf_memory_backend'"
      echo "  no such override: $cf_memory_override"
      printf '  available: inmemory'
      for f in "$cf_memory_dir"/docker-compose.*.yaml; do
        [[ -f "$f" ]] || continue
        name="${f##*/docker-compose.}"
        printf ' %s' "${name%.yaml}"
      done
      echo
    } >&2
    exit 2
  fi
  compose_files+=(-f "$cf_memory_override")
fi
