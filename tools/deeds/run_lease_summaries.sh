#!/bin/bash
# AI summaries of all oil & gas lease documents from the Keith lease sweep, then answers -> S3.
# Start with:  systemd-run --unit leases-ai /opt/deeds/run_lease_summaries.sh   Progress: journalctl -u leases-ai -f
BUCKET=landco-documents-123456789012
TAG=${1:-full}
cd /opt/deeds
/opt/deeds/venv/bin/python summarize_leases.py --out /var/lib/deeds/keith_leases --tag "$TAG" --model claude-opus-5-5; rc=$?
aws s3 sync "/var/lib/deeds/keith_leases/ai/$TAG" "s3://$BUCKET/deeds/keith-leases/_ai/$TAG" --only-show-errors --region us-east-2 \
    && echo "synced to S3"
echo "summaries exit code $rc"
