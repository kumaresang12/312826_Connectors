# Demo Postgres for the postgres-cdc integration demo (Part C / I1).
#
# The stock debezium/postgres:16 image ships decoderbufs / pgoutput /
# test_decoding but NOT wal2json, which the reference connector's real
# replication client consumes. It already has the PGDG apt source
# configured, so we just add the wal2json plugin package on top.
FROM debezium/postgres:16

RUN apt-get update \
    && apt-get install -y --no-install-recommends postgresql-16-wal2json \
    && rm -rf /var/lib/apt/lists/*
