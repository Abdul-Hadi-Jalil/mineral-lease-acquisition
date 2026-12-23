"""Load a deed scrape (_index.jsonl in the private documents bucket) into the deeds.* tables.

Runs on the laptop through the database tunnel, as landco_loader. The index is streamed from S3 and
never written to disk. Safe to re-run: documents are upserted, their legal lines and names replaced.

Usage (from the code folder, tunnel open):
  uv run --no-project --python 3.12 --with "psycopg[binary]" python tools/deeds/load_deeds.py \
      --county-fips 101 --s3-prefix deeds/keith [--dry-run]
"""
import argparse
import datetime as dt
import json
import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "db" / "loader"))
import dbconn  # noqa: E402

BUCKET = "landco-documents-123456789012"


def d(s):
    return dt.datetime.strptime(s, "%m/%d/%Y").date() if s else None


def t(s):
    return dt.datetime.strptime(s, "%I:%M %p").time() if s else None


def read_index(prefix):
    out = subprocess.run(["aws", "s3", "cp", f"s3://{BUCKET}/{prefix}/_index.jsonl", "-",
                          "--profile", dbconn.PROFILE, "--region", dbconn.REGION],
                         capture_output=True, text=True, encoding="utf-8")
    if out.returncode:
        sys.exit(f"could not read index: {out.stderr.strip()}")
    return [json.loads(x) for x in out.stdout.splitlines() if x.strip()]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--county-fips", required=True)
    ap.add_argument("--s3-prefix", required=True)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    rows = read_index(a.s3_prefix.rstrip("/"))
    searches = [r for r in rows if r["kind"] == "search"]
    docs = [r for r in rows if r["kind"] == "instrument"]
    print(f"index: {len(searches)} searches, {len(docs)} documents, "
          f"{sum(1 for x in docs if x.get('pdf_s3_keys'))} with PDF, "
          f"{sum(len(x.get('pdf_s3_keys') or []) for x in docs)} PDF copies")
    for s in searches:
        print(f"  {s['label']}: site says {s['records_found']}, collected {s['records_saved']}")
    if a.dry_run:
        return
    cf = a.county_fips
    loc = lambda key: f"s3://{BUCKET}/{key}" if key else None
    inst_rows, legal_rows, party_rows = [], [], []
    for x in docs:
        inst_rows.append((cf, x["instrument_no"], d(x.get("instrument_date")), d(x.get("filing_date")),
                          t(x.get("filing_time")), x["type_code"], x.get("type_name"), x.get("remarks") or None,
                          loc(x["detail_s3_key"]), [loc(k) for k in x.get("pdf_s3_keys") or []] or None,
                          x.get("pdf_sha256"), x.get("pdf_bytes"),
                          x["fetched_at"]))
        for i, l in enumerate(x["legal"], 1):
            legal_rows.append((cf, x["instrument_no"], i, l["section"], l["township"], l["range"],
                               l["quarters"], l["remarks"], l["raw_line"], loc(l.get("pdf_s3_key"))))
        for role in ("grantor", "grantee"):
            for i, name in enumerate(x[role + "s"], 1):
                party_rows.append((cf, x["instrument_no"], role, i, name))
    nos = [x["instrument_no"] for x in docs]
    # executemany is pipelined by psycopg 3: one network round trip per batch, not per row (the tunnel is slow)
    with dbconn.connect("landco_loader") as c, c.cursor() as cur:
        cur.executemany("""
                INSERT INTO deeds.instrument (county_fips, instrument_no, instrument_date, filing_date, filing_time,
                    type_code, type_name, remarks, detail_location, pdf_locations, pdf_sha256, pdf_bytes, fetched_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (county_fips, instrument_no) DO UPDATE SET
                    instrument_date=EXCLUDED.instrument_date, filing_date=EXCLUDED.filing_date,
                    filing_time=EXCLUDED.filing_time, type_code=EXCLUDED.type_code, type_name=EXCLUDED.type_name,
                    remarks=EXCLUDED.remarks, detail_location=EXCLUDED.detail_location,
                    pdf_locations=COALESCE(EXCLUDED.pdf_locations, deeds.instrument.pdf_locations),
                    pdf_sha256=COALESCE(EXCLUDED.pdf_sha256, deeds.instrument.pdf_sha256),
                    pdf_bytes=COALESCE(EXCLUDED.pdf_bytes, deeds.instrument.pdf_bytes),
                    fetched_at=EXCLUDED.fetched_at""", inst_rows)
        cur.execute("DELETE FROM deeds.legal WHERE county_fips=%s AND instrument_no = ANY(%s)", (cf, nos))
        cur.execute("DELETE FROM deeds.party WHERE county_fips=%s AND instrument_no = ANY(%s)", (cf, nos))
        cur.executemany("""INSERT INTO deeds.legal (county_fips, instrument_no, line_no, section, township, range,
                           quarters, remarks, raw_line, pdf_location)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""", legal_rows)
        cur.executemany("""INSERT INTO deeds.party (county_fips, instrument_no, role, position, name)
                           VALUES (%s,%s,%s,%s,%s)""", party_rows)
        for s in searches:
            q = s["search"]
            run_id = c.execute("""
                INSERT INTO deeds.search_run (county_fips, township, range, section, searched_at,
                    records_found, records_saved, pages_location) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (county_fips, township, range, section, searched_at) DO UPDATE
                    SET records_found=EXCLUDED.records_found RETURNING run_id""",
                (cf, q["t"], q["r"], q.get("s"), s["searched_at"], s["records_found"], s["records_saved"],
                 loc(s["s3_prefix"]))).fetchone()[0]
            c.execute("DELETE FROM deeds.search_hit WHERE run_id=%s", (run_id,))
            cur.executemany("INSERT INTO deeds.search_hit (run_id, county_fips, instrument_no) VALUES (%s,%s,%s)",
                            [(run_id, cf, inst) for inst in sorted(set(s["instruments"]))])
        c.commit()
        n = c.execute("""SELECT count(*), count(pdf_locations), coalesce(sum(cardinality(pdf_locations)),0)
                         FROM deeds.instrument WHERE county_fips=%s""", (cf,)).fetchone()
        print(f"loaded. deeds.instrument for county {cf}: {n[0]} documents, {n[1]} with PDF, {n[2]} PDF copies")


if __name__ == "__main__":
    main()
