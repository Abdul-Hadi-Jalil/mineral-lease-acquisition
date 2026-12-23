"""Load a county-wide lease sweep (_index.jsonl written by build_index.py) into deeds.lease_document.

Runs on the laptop through the database tunnel, as landco_loader. The index is streamed from S3 and never
written to disk. Safe to re-run: rows are upserted by (county_fips, instrument_no). The month-search records in
the index are not loaded (they are a log of what was searched, kept in S3 under _search/).

Usage (from the code folder, tunnel open):
  uv run --no-project --python 3.12 --with "psycopg[binary]" python tools/deeds/load_lease_sweep.py \
      --county-fips 101 --s3-prefix deeds/keith-leases --source "keith lease sweep 2026-12-22" [--dry-run]
"""
import argparse
import collections
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from load_deeds import BUCKET, d, read_index, t, dbconn  # noqa: E402
from sweep_leases import PDF_TYPES  # noqa: E402  (oil & gas type codes)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--county-fips", required=True)
    ap.add_argument("--s3-prefix", required=True)
    ap.add_argument("--source", required=True)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    docs = [r for r in read_index(a.s3_prefix.rstrip("/")) if r["kind"] == "instrument"]
    cat = lambda code: "oil_gas" if code.upper() in PDF_TYPES else "general_lease"
    print(f"index: {len(docs)} documents, {sum(1 for x in docs if x.get('pdf_s3_keys'))} with PDF;",
          dict(collections.Counter(cat(x["type_code"]) for x in docs)))
    if a.dry_run:
        return
    loc = lambda key: f"s3://{BUCKET}/{key}" if key else None
    rows = [(a.county_fips, x["instrument_no"], d(x.get("instrument_date")), d(x.get("filing_date")),
             t(x.get("filing_time")), x["type_code"], x.get("type_name"), cat(x["type_code"]),
             x.get("grantors") or [], x.get("grantees") or [],
             json.dumps([{k: l.get(k) for k in ("raw_line", "section", "township", "range", "quarters", "remarks")}
                         for l in x.get("legal") or []]),
             x.get("remarks") or None, loc(x.get("detail_s3_key")),
             [loc(k) for k in x.get("pdf_s3_keys") or []] or None, x.get("pdf_sha256"), x.get("pdf_bytes"),
             x.get("fetched_at"), a.source) for x in docs]
    with dbconn.connect("landco_loader") as c, c.cursor() as cur:
        cur.executemany("""
            INSERT INTO deeds.lease_document (county_fips, instrument_no, instrument_date, filing_date, filing_time,
                type_code, type_name, category, grantors, grantees, legal, remarks, detail_location, pdf_locations,
                pdf_sha256, pdf_bytes, fetched_at, source)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (county_fips, instrument_no) DO UPDATE SET
                instrument_date=EXCLUDED.instrument_date, filing_date=EXCLUDED.filing_date,
                filing_time=EXCLUDED.filing_time, type_code=EXCLUDED.type_code, type_name=EXCLUDED.type_name,
                category=EXCLUDED.category, grantors=EXCLUDED.grantors, grantees=EXCLUDED.grantees,
                legal=EXCLUDED.legal, remarks=EXCLUDED.remarks, detail_location=EXCLUDED.detail_location,
                pdf_locations=EXCLUDED.pdf_locations, pdf_sha256=EXCLUDED.pdf_sha256, pdf_bytes=EXCLUDED.pdf_bytes,
                fetched_at=EXCLUDED.fetched_at, source=EXCLUDED.source, loaded_at=now()""", rows)
        c.commit()
        n = c.execute("""SELECT category, count(*), count(pdf_locations) FROM deeds.lease_document
                         WHERE county_fips=%s GROUP BY 1 ORDER BY 1""", (a.county_fips,)).fetchall()
        print("loaded. deeds.lease_document:", n)


if __name__ == "__main__":
    main()
