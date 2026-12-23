#!/bin/bash
# Keith County lease sweep on the admin server: list every month 1988 -> now (all types), open/download
# only the lease-type documents -> section-folder layout + index -> S3 (deeds/keith-leases/).
# Start with:  systemd-run --unit leases-run /opt/deeds/run_keith_leases.sh   Progress: journalctl -u leases-run -f
BUCKET=landco-documents-123456789012
cd /opt/deeds
python3 sweep_leases.py --county 68 --out /var/lib/deeds/keith_leases --from 1988-01; rc=$?
python3 build_index.py --out /var/lib/deeds/keith_leases --publish /var/lib/deeds/keith_leases_publish \
    --s3-prefix deeds/keith-leases --bucket "$BUCKET" || exit 1
aws s3 sync /var/lib/deeds/keith_leases_publish "s3://$BUCKET/deeds/keith-leases" --only-show-errors --region us-east-2 \
    && echo "synced to S3"
echo "sweep exit code $rc"
