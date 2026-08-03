#!/usr/bin/env sh
# Seed the demo bucket with the sample ingest fixtures in ./sample-data.
#
# IMPORTANT: this WRITES to S3, so it needs a principal with s3:PutObject on
# the bucket. The connector's own role (arn:...:role/platform-s3-readonly) is
# READ-ONLY and cannot run this — hand it to whoever owns the bucket, or run
# it with a temporary write-capable profile. The connector then reads what
# this uploads, using only s3:ListBucket + s3:GetObject.
#
# Usage:
#   BUCKET=accenture-bucket-252627-927382858966 \
#   AWS_PROFILE=<write-capable-profile> \
#   sh deploy/local/fixtures/s3/seed-bucket.sh
#
# Env knobs:
#   BUCKET      REQUIRED   target bucket (no s3:// prefix)
#   PREFIX      default '' (keys already carry the "ingest/" path)
#   REGION      default eu-west-2
#   DRY_RUN     set to 1 to preview the sync without uploading
#
# Auth: uses the standard AWS CLI credential chain (AWS_PROFILE, env vars,
# AWS_ACCESS_KEY_ID/SECRET, SSO, etc). Nothing is read from this repo.
set -eu

BUCKET="${BUCKET:-}"
PREFIX="${PREFIX:-}"
REGION="${REGION:-eu-west-2}"

if [ -z "${BUCKET}" ]; then
    echo "ERROR: BUCKET is required (export BUCKET=<your-bucket>)" >&2
    exit 2
fi
if ! command -v aws >/dev/null 2>&1; then
    echo "ERROR: aws CLI not found on PATH" >&2
    exit 2
fi

SRC="$(CDPATH= cd -- "$(dirname -- "$0")/sample-data" && pwd)"
DEST="s3://${BUCKET}/${PREFIX}"

echo "==> seeding ${DEST} from ${SRC}"
echo "    region : ${REGION}"
echo "    (requires s3:PutObject — the read-only connector role cannot do this)"

DRY=""
[ "${DRY_RUN:-0}" = "1" ] && DRY="--dryrun"

# --size-only keeps re-runs idempotent; content-type is guessed by the CLI.
aws s3 sync "${SRC}/" "${DEST}" \
    --region "${REGION}" \
    --size-only \
    ${DRY}

echo ""
echo "==> done. Verify read-only from the connector, e.g.:"
echo "    curl -s -H 'content-type: application/json' \\"
echo "      -H 'x-cf-principal: spiffe://local/register-sh' \\"
echo "      -X POST http://localhost:8080/v1/connectors/<INSTANCE_ID>:execute \\"
echo "      -d '{\"capability\":\"list_objects\",\"input\":{\"max_keys\":50}}'"
