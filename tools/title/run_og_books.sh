#!/bin/bash
# Full Arthur oil and gas book run on the admin server (Batch API). Resumable: run it again to continue.
# Start: systemd-run --unit og-full /opt/title/run_og_books.sh og-20261231
# Progress: journalctl -u og-full -f
RUN=${1:?run label}
PY=/opt/deeds/venv/bin/python
B="$PY -W ignore /opt/title/og_books.py"
DIR=/var/lib/title/og-books/$RUN
S3=s3://landco-documents-123456789012/county-scans/_ai/og-books/$RUN
cd /opt/title
wait_phase() {  # collect until every batch of the phase has ended; retry failures once
  for pass in 1 2; do
    while true; do
      out=$($B collect --run "$RUN" --phase "$1"); echo "$(date -u +%H:%M) $(echo "$out" | tail -1)"
      echo "$out" | tail -1 | grep -q " 0 batches still running" && break
      sleep 120
    done
    [ "$pass" = 1 ] && grep -q '"error"' "$DIR/failed_$1.jsonl" 2>/dev/null \
      && { echo "retrying failed $1 requests"; $B submit --run "$RUN" --phase "$1" --retry; } || break
  done
}
$B submit --run "$RUN" --phase pages
wait_phase pages
$B plan-docs --run "$RUN"
$B submit --run "$RUN" --phase docs
wait_phase docs
$B pack --run "$RUN"
aws s3 sync "$DIR" "$S3" --only-show-errors --region us-east-2 && echo "answers copied to S3"
echo "done"
