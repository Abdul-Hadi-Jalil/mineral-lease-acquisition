"""Load the Arthur oil and gas book documents (og_books.py answers) into deeds.lease_document, county 005.

Same table as the Keith lease sweep + AI summaries (migrations 010/011), so the lease status view and the
"Old oil & gas leases" map view pick the Arthur leases up as well. Arthur has no online instrument numbers:
each document is identified by its book and first book page, e.g. "O&G 4/1" (scan page if no page number).
Runs on the laptop through the database tunnel, as landco_loader. Safe to re-run (upsert per document).

Usage (from the code folder, tunnel open):
  uv run --no-project --python 3.12 --with "psycopg[binary]" python tools/title/load_og_books.py \
      --run og-20261231 [--dry-run]
"""
import argparse
import collections
import datetime as dt
import json
import pathlib
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "db" / "loader"))
import dbconn  # noqa: E402
from psycopg.types.json import Jsonb  # noqa: E402

BUCKET = "landco-documents-123456789012"
FIPS = "005"  # Arthur County


def iso(v):
    try:
        return dt.date.fromisoformat(v) if v else None
    except ValueError:
        return None


def num(v):
    m = re.fullmatch(r"\s*[TRS]?\s*(\d{1,3})\s*[NW]?\s*", v or "")
    return (m.group(1).lstrip("0") or None) if m else None


def doc_id(r, used):
    bp = next((p for p in r["book_pages"] if re.fullmatch(r"\d+", p or "")), None)
    base = f"O&G {r['book']}/{bp}" if bp else f"O&G {r['book']}/scan {r['pages'][0]}"
    n, i = base, 2
    while n in used:
        n, i = f"{base} ({i})", i + 1
    used.add(n)
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    src = f"s3://{BUCKET}/county-scans/_ai/og-books/{a.run}/documents.jsonl"
    with tempfile.TemporaryDirectory() as tmp:
        f = pathlib.Path(tmp) / "documents.jsonl"
        r = subprocess.run(["aws", "s3", "cp", src, str(f), "--profile", dbconn.PROFILE, "--region", dbconn.REGION,
                            "--only-show-errors"], capture_output=True, text=True)
        if r.returncode:
            sys.exit(f"could not read {src}: {r.stderr.strip()}")
        recs = [json.loads(x) for x in open(f, encoding="utf-8") if x.strip()]
    recs.sort(key=lambda r: (int(r["book"]), r["pages"][0]))
    used, rows = set(), []
    for r in recs:
        x = r["result"]
        kind = x["document_kind"]
        lease_like = kind in ("Oil and gas lease", "Memorandum of lease", "Ratification")
        frm, to = (x["lessor"], x["lessee"]) if lease_like or not x["transfer"]["from"] else \
            (x["transfer"]["from"], x["transfer"]["to"])
        legal = [{"raw_line": l["raw_line"], "section": num(l["section"]), "township": num(l["township"]),
                  "range": num(l["range"]), "quarters": l["quarters"] or None, "remarks": l["county"] or None}
                 for l in x["legal_lines"]]
        details = {k: v for k, v in x.items() if k not in ("summary", "document_kind", "needs_review")}
        details.update(scan_pages=r["pages"], book_pages=r["book_pages"], book=r["book"])
        rows.append(dict(
            county_fips=FIPS, instrument_no=doc_id(r, used), instrument_date=iso(x["lease_date_iso"]),
            filing_date=iso(x["filing_date_iso"]), type_code="OGBOOK", type_name=kind, category="oil_gas",
            grantors=[frm] if frm else [], grantees=[to] if to else [], legal=Jsonb(legal),
            remarks=f"Arthur O&G Book {r['book']}, scan pages {r['pages'][0]}-{r['pages'][-1]}",
            pdf_locations=[f"s3://{BUCKET}/{r['s3_key']}#pages={r['pages'][0]}-{r['pages'][-1]}"],
            source=f"arthur og books 4-5 ({a.run})",
            ai_summary=x["summary"] or "-", document_kind=kind, needs_review=bool(x["needs_review"]),
            ai_details=Jsonb(details), ai_model=r["model"], ai_date=r["read_at"]))
    print(len(rows), "documents;", dict(collections.Counter(r["document_kind"] for r in rows)))
    print("with land lines:", sum(1 for r in rows if r["legal"].obj), "| needs review:",
          sum(r["needs_review"] for r in rows), "| no filing date:", sum(r["filing_date"] is None for r in rows))
    if a.dry_run:
        return
    cols = list(rows[0])
    upd = ", ".join(f"{c}=EXCLUDED.{c}" for c in cols if c not in ("county_fips", "instrument_no"))
    with dbconn.connect("landco_loader") as c:
        c.execute("DELETE FROM deeds.lease_document WHERE county_fips=%s AND source=%s AND NOT (instrument_no = ANY(%s))",
                  (FIPS, rows[0]["source"], [r["instrument_no"] for r in rows]))
        with c.cursor() as cur:
            cur.executemany(f"INSERT INTO deeds.lease_document ({', '.join(cols)}) VALUES "
                            f"({', '.join('%(' + k + ')s' for k in cols)}) "
                            f"ON CONFLICT (county_fips, instrument_no) DO UPDATE SET {upd}", rows)
        n = c.execute("SELECT count(*), count(*) FILTER (WHERE document_kind IN ('Oil and gas lease','Memorandum of lease')) "
                      "FROM deeds.lease_document WHERE county_fips=%s", (FIPS,)).fetchone()
    print("Arthur rows in deeds.lease_document:", n[0], "| leases:", n[1])


if __name__ == "__main__":
    main()
