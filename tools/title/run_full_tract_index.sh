#!/bin/bash
# Full tract index run on the admin server (Batch API). Resumable: run it again to continue.
# Start: systemd-run --unit ti-full /opt/title/run_full_tract_index.sh full-20261230
# Progress: journalctl -u ti-full -f
RUN=${1:?run label}
PY=/opt/deeds/venv/bin/python
B="$PY /opt/title/batch_tract_index.py"
DIR=/var/lib/title/tract-index/$RUN
S3=s3://landco-documents-123456789012/county-scans/_ai/tract-index/$RUN
cd /opt/title
wait_phase() {  # collect until every batch of the phase has ended; retry failures once
  for pass in 1 2; do
    while true; do
      out=$($B collect --run "$RUN" --phase "$1"); echo "$(date -u +%H:%M) $1: $(echo "$out" | tail -1)"
      echo "$out" | tail -1 | grep -q " 0 batches still running" && break
      sleep 120
    done
    [ "$pass" = 1 ] && [ -s "$DIR/failed_$1.jsonl" ] && grep -q '"error"' "$DIR/failed_$1.jsonl" \
      && { echo "retrying failed $1 requests"; $B submit --run "$RUN" --phase "$1" --retry; rm -f "$DIR/failed_$1.jsonl"; } \
      || break
  done
}
$B submit --run "$RUN" --phase classify
wait_phase classify
$B plan-read --run "$RUN"
$B submit --run "$RUN" --phase read
wait_phase read
$B pack --run "$RUN"
aws s3 sync "$DIR" "$S3" --only-show-errors --region us-east-2 && echo "answers copied to S3"
echo "done"
