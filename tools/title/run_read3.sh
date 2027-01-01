#!/bin/bash
# Third read of the tract index pages with disagreeing lines (Batch API). Resumable: run it again to continue.
# Start: systemd-run --unit ti-read3 /opt/title/run_read3.sh read3-20261231 full-20261230 /var/lib/title/read3_pages.tsv
# Progress: journalctl -u ti-read3 -f
RUN=${1:?run label}; FROM=${2:?full run}; PAGES=${3:?pages file}
PY=/opt/deeds/venv/bin/python
B="$PY /opt/title/batch_tract_index.py"
DIR=/var/lib/title/tract-index/$RUN
S3=s3://landco-documents-123456789012/county-scans/_ai/tract-index/$RUN
cd /opt/title
[ -s "$DIR/jobs_read.jsonl" ] || $B plan-read3 --run "$RUN" --from-run "$FROM" --pages "$PAGES"
[ -s "$DIR/batches_read.json" ] || $B submit --run "$RUN" --phase read
for pass in 1 2; do
  while true; do
    out=$($B collect --run "$RUN" --phase read); echo "$(date -u +%H:%M) read3: $(echo "$out" | tail -1)"
    echo "$out" | tail -1 | grep -q " 0 batches still running" && break
    sleep 120
  done
  [ "$pass" = 1 ] && [ -s "$DIR/failed_read.jsonl" ] && grep -q '"error"' "$DIR/failed_read.jsonl" \
    && { echo "retrying failed requests"; $B submit --run "$RUN" --phase read --retry; rm -f "$DIR/failed_read.jsonl"; } \
    || break
done
$B pack --run "$RUN"
aws s3 sync "$DIR" "$S3" --only-show-errors --region us-east-2 && echo "answers copied to S3"
echo "done"
