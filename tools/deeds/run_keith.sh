#!/bin/bash
# Full Keith run on the admin server: scrape (resumable) -> section-folder layout + index -> S3.
# Start with:  systemd-run --unit deeds-run /opt/deeds/run_keith.sh     Progress: journalctl -u deeds-run -f
BUCKET=landco-documents-123456789012
cd /opt/deeds
python3 scrape_deeds.py --plan keith_tier2_plan.json --out /var/lib/deeds/keith; rc=$?
python3 build_index.py --out /var/lib/deeds/keith --publish /var/lib/deeds/keith_publish \
    --s3-prefix deeds/keith --bucket "$BUCKET" || exit 1
aws s3 sync /var/lib/deeds/keith_publish "s3://$BUCKET/deeds/keith" --only-show-errors --region us-east-2 \
    && echo "synced to S3"
echo "scrape exit code $rc"
