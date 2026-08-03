"""postgres-cdc — reference Postgres logical-replication CDC connector."""

from cf_connector_postgres_cdc.connector import (
    POISON_PK_VALUE,
    PostgresCDCConnector,
    RawChange,
    ReplicationClient,
)

__all__ = [
    "POISON_PK_VALUE",
    "PostgresCDCConnector",
    "RawChange",
    "ReplicationClient",
]

__version__ = "0.1.0"
