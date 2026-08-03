Sample ingest data for the aws-s3 connector demo.

These objects live under the "ingest/" prefix of the demo bucket and are
read (never written) by the connector's list_objects / sync_objects /
get_object capabilities. Regenerate or extend freely — the connector only
requires s3:ListBucket + s3:GetObject on this prefix.
