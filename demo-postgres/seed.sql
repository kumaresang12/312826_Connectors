-- Demo fixture for the postgres-cdc reference connector (Part C / I1).
--
-- Mounted into the `demo-postgres` service's
-- /docker-entrypoint-initdb.d/, so it runs exactly once on the first
-- initialisation of that container's data directory. It creates the
-- smallest shape the connector's `stream_changes` capability needs:
--
--   * a `demo` schema with one table `demo.orders`
--   * REPLICA IDENTITY FULL so UPDATE/DELETE carry the old row image
--   * a login+replication role `cf_repl` (the connector's `user`)
--   * a publication `demo_pub` scoping `demo.orders`
--   * a logical replication slot `demo_slot` on the `wal2json` plugin
--
-- The connector consumes `demo_slot` via pg_logical_slot_peek_changes /
-- pg_replication_slot_advance, so the slot IS the durable cursor: a
-- worker restart resumes from confirmed_flush_lsn with no re-emit.

CREATE SCHEMA IF NOT EXISTS demo;

CREATE TABLE IF NOT EXISTS demo.orders (
    id          serial PRIMARY KEY,
    total       numeric(12, 2) NOT NULL DEFAULT 0,
    updated_at  timestamptz    NOT NULL DEFAULT now()
);

-- UPDATE/DELETE change events need the pre-image; FULL identity makes
-- wal2json emit a complete `identity` block for those actions.
ALTER TABLE demo.orders REPLICA IDENTITY FULL;

-- Dedicated login role with REPLICATION so it can consume the slot via
-- the pg_logical_slot_* SQL functions. Password matches the value the
-- register script writes into Vault (see register.sh).
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'cf_repl') THEN
        CREATE ROLE cf_repl WITH LOGIN REPLICATION PASSWORD 'demo';
    END IF;
END
$$;

GRANT USAGE ON SCHEMA demo TO cf_repl;
GRANT SELECT ON ALL TABLES IN SCHEMA demo TO cf_repl;
ALTER DEFAULT PRIVILEGES IN SCHEMA demo GRANT SELECT ON TABLES TO cf_repl;

-- Publication the connector validates (`publication` config field).
-- wal2json itself filters via its `add-tables` option, but the
-- publication keeps the connector's pgoutput-shaped contract honest.
CREATE PUBLICATION demo_pub FOR TABLE demo.orders;

-- Logical replication slot on the wal2json output plugin. Created by
-- the superuser at init time; `cf_repl` consumes it at run time.
SELECT pg_create_logical_replication_slot('demo_slot', 'wal2json');
