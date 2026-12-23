"""Load AI deed summaries (answer files from summarize_deeds.py) into deeds.instrument (migration 008).

The admin server syncs <out>/ai/<tag>/ to s3://<bucket>/deeds/<county>/_ai/<tag>/; this script reads them from
there and runs on the laptop through the database tunnel, as landco_loader. Only the chosen tag is loaded.
Safe to re-run: the summary columns of each document are overwritten with the files' content.

Usage (from the code folder, tunnel open):
  uv run --no-project --python 3.12 --with "psycopg[binary]" python tools/deeds/load_ai_summaries.py \
      --county-fips 101 --s3-prefix deeds/keith --tag full [--dry-run]
"""
import argparse
import json
import pathlib
import subprocess
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "db" / "loader"))
import dbconn  # noqa: E402

BUCKET = "landco-documents-123456789012"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--county-fips", required=True)
    ap.add_argument("--s3-prefix", required=True)
    ap.add_argument("--tag", required=True)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    src = f"s3://{BUCKET}/{a.s3_prefix.rstrip('/')}/_ai/{a.tag}/"
    with tempfile.TemporaryDirectory() as tmp:  # deleted at the end; holds only the small answer files
        r = subprocess.run(["aws", "s3", "cp", src, tmp, "--recursive", "--exclude", "*", "--include", "*.json",
                            "--profile", dbconn.PROFILE, "--region", dbconn.REGION, "--only-show-errors"],
                           capture_output=True, text=True)
        if r.returncode:
            sys.exit(f"could not read {src}: {r.stderr.strip()}")
        recs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(pathlib.Path(tmp).glob("*.json"))]
    if not recs:
        sys.exit(f"no answer files in {src}")
    rows = []
    for x in recs:
        res = dict(x["result"])
        summary, reservation, review = res.pop("summary"), res.pop("mineral_reservation"), res.pop("needs_review")
        res.update(prompt_version=x["prompt_version"], effort=x["effort"], served_by=x["served_by"],
                   cost_usd=x["cost_usd"])
        rows.append((summary, reservation, review, json.dumps(res), x["model"], x["date"],
                     a.county_fips, x["instrument_no"]))
    print(f"{len(rows)} answers in {src}: "
          f"reservation Yes {sum(r[1] == 'Yes' for r in rows)} / No {sum(r[1] == 'No' for r in rows)} / "
          f"Unclear {sum(r[1] == 'Unclear' for r in rows)}; needs review {sum(bool(r[2]) for r in rows)}; "
          f"cost ${sum(x['cost_usd'] for x in recs):.2f}")
    if a.dry_run:
        return
    with dbconn.connect("landco_loader") as c, c.cursor() as cur:
        known = {r[0] for r in c.execute("SELECT instrument_no FROM deeds.instrument WHERE county_fips=%s",
                                         (a.county_fips,))}
        unknown = [r[7] for r in rows if r[7] not in known]
        if unknown:
            sys.exit(f"STOP: {len(unknown)} answer files have no document in the DB: {unknown[:10]}")
        cur.executemany("""UPDATE deeds.instrument SET ai_summary=%s, mineral_reservation=%s, needs_review=%s,
                               ai_details=%s::jsonb, ai_model=%s, ai_date=%s
                           WHERE county_fips=%s AND instrument_no=%s""", rows)
        c.commit()
        n = c.execute("""SELECT count(*) FILTER (WHERE pdf_locations IS NOT NULL), count(ai_summary),
                                count(*) FILTER (WHERE mineral_reservation='Yes'), count(*) FILTER (WHERE needs_review)
                         FROM deeds.instrument WHERE county_fips=%s""", (a.county_fips,)).fetchone()
        print(f"loaded. county {a.county_fips}: {n[0]} documents with a scan, {n[1]} with a summary, "
              f"{n[2]} with a mineral reservation, {n[3]} need review")


if __name__ == "__main__":
    main()
