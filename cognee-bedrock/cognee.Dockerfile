# Cognee + the AWS extra, so LLM_PROVIDER=bedrock actually works.
#
# The published `cognee/cognee:main` image ships neither dependency —
# upstream puts both behind the `cognee[aws]` extra — and each is required
# for a different reason:
#
# * boto3: the Bedrock LLM adapter and LiteLLM's Bedrock embedding path
#   both sign their requests through it.
# * s3fs: `tasks/ingestion/resolve_data_directories.py` imports it on every
#   ingest when AWS credentials are merely *present* (`is not None`), with
#   no regard for STORAGE_BACKEND or whether any path is an s3:// URL. So
#   handing Cognee Bedrock credentials silently makes S3 support mandatory
#   even though nothing here reads from S3 — without it every
#   `POST /api/v1/add` returns 500 `No module named 's3fs'`.
#
# Both go in one resolve, constrained to the fsspec already in the image so
# the install cannot upgrade a package cognee itself pins. Reading that
# version at build time rather than hardcoding it keeps the constraint correct
# when `cognee/cognee:main` moves.
#
# Expect pip to settle on a very old s3fs (0.4.2). Modern s3fs needs
# aiobotocore, whose botocore pin is incompatible with current boto3, so
# satisfying it would force a boto3 downgrade — the wrong trade, since boto3
# is the half that does real work (signing Bedrock calls) while s3fs only has
# to import: `fs` is used exclusively for s3:// inputs, which this deployment
# never passes. The verification below is what makes that safe to rely on.
#
# The image has no pip and no uv (it is a uv-managed venv), but ensurepip
# is stdlib and bundles a working pip, so this needs no extra tooling and
# no additional base image.
FROM cognee/cognee:main

RUN /app/.venv/bin/python -m ensurepip --upgrade \
    && echo "fsspec==$(/app/.venv/bin/python -c 'import fsspec; print(fsspec.__version__)')" > /tmp/constraints.txt \
    && /app/.venv/bin/python -m pip install --no-cache-dir -c /tmp/constraints.txt boto3 s3fs \
    && rm /tmp/constraints.txt

# Fail the build, not the first ingest, if the venv is not actually usable:
# s3fs must import *and* instantiate the way resolve_data_directories.py
# calls it, and cognee's own fsspec must be untouched.
RUN /app/.venv/bin/python -c "\
import boto3, fsspec, s3fs; \
s3fs.S3FileSystem(key='x', secret='y', token=None, anon=False); \
print('boto3', boto3.__version__, '| s3fs', s3fs.__version__, '| fsspec', fsspec.__version__)"
