"""Load the scan file register (deeds.scan_file) from a manifest written by scan_manifest.py.

Each file is classified by its folder and name: tract index (township from the file name), complete deed or
oil and gas book, raw county scan, client spreadsheet, or unknown. A file with the same sha256 as an earlier
one (S3 key order: arthur before keith, older received date first) is marked duplicate_of that file.
Safe to re-run: rows are upserted by s3_key.

Usage (from the code folder, tunnel open):
  uv run --no-project --python 3.12 --with "psycopg[binary]" python tools/title/register_scans.py \
      --manifest manifest.tsv [--dry-run]
"""
import argparse
import collections
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "db" / "loader"))
import dbconn  # noqa: E402

SOURCE = {"arthur": "Arthur County Records (client shared folder)",
          "keith": "Keith County Records (client shared folder)"}
TWP = re.compile(r"(\d{2})[NM]-(\d{2})W", re.I)


def classify(key):
    parts = key.split("/")                     # county-scans/<county>/received-YYYY-MM-DD/...
    county, received = parts[1], parts[2].removeprefix("received-")
    name = parts[-1]
    low = key.lower()
    kind, rec, twp, book, notes = "unknown", None, None, None, None
    m = TWP.search(name)
    bk = re.search(r"(Deed|Oil and Gas) Book (\d+)", name, re.I)
    if name.lower().endswith(".xlsx"):
        kind = "client_spreadsheet"
        rec = "arthur" if "arthur" in name.lower() else "keith"
        notes = "client's own AI summary of the tract index" if "tract index" in name.lower() else "client's imaging list"
    elif name.lower().startswith("deed book 7 page"):
        kind, rec, book, notes = "deed_book", "arthur", "Deed 7", "single page rescan"
    elif "lane and williams" in low:
        notes = "content not checked yet"
    elif "complete county record books" in low and bk:
        kind = "deed_book" if bk.group(1).lower() == "deed" else "og_book"
        rec, book = "arthur", ("Deed " if kind == "deed_book" else "O&G ") + bk.group(2)
    elif "original scan book" in low or ("raw files from county" in low and bk):
        kind, rec, book = "raw_scan", "arthur", "Deed " + bk.group(2) if bk else None
        notes = "piece of the complete book"
    elif "scanned-image" in name.lower():
        kind, rec, notes = "raw_scan", "arthur", "loose scan from the county, content not checked yet"
    elif m:
        kind = "tract_index"
        twp = f"{m.group(1)}N-{m.group(2)}W"
        rec = "arthur" if int(m.group(1)) >= 17 else "keith"
        if "rescan" in name.lower():
            notes = "rescan"
        if name[2:3].upper() == "M":
            notes = "file name says 15M, read as 15N"
    elif name.lower().startswith(("missing pages", "missed pages")):
        kind, rec, notes = "tract_index", "arthur", "pages added to fill gaps; township per page"
    elif re.match(r"\d{4}-\d{2}-\d{2} ", name):
        notes = "single dated scan, content not checked yet"
    return dict(county=county, received_date=received, file_kind=kind, record_county=rec,
                township=twp, book=book, file_name=name, notes=notes)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    rows = []
    for line in open(a.manifest, encoding="utf-8"):
        f = line.rstrip("\n").split("\t")
        if len(f) != 4 or not f[0].startswith("county-scans/"):
            continue
        r = classify(f[0])
        r.update(s3_key=f[0], bytes=int(f[1]), sha256=f[2], pages=int(f[3]) if f[3] else None,
                 source_folder=SOURCE[r["county"]])
        rows.append(r)
    rows.sort(key=lambda r: r["s3_key"])
    first = {}
    for r in rows:
        r["duplicate_of"] = first.get(r["sha256"])
        first.setdefault(r["sha256"], r["s3_key"])
    print(len(rows), "files;", collections.Counter((r["record_county"], r["file_kind"]) for r in rows if not r["duplicate_of"]))
    print(sum(1 for r in rows if r["duplicate_of"]), "duplicates")
    if a.dry_run:
        for r in rows:
            print(r["file_kind"], r["record_county"], r["township"] or r["book"] or "", "DUP" if r["duplicate_of"] else "", r["file_name"])
        return
    cols = ["s3_key", "county", "received_date", "source_folder", "file_kind", "record_county", "township",
            "book", "file_name", "bytes", "pages", "sha256", "duplicate_of", "notes"]
    upd = ", ".join(f"{c} = EXCLUDED.{c}" for c in cols[1:]) + ", loaded_at = now()"
    q = (f"INSERT INTO deeds.scan_file ({', '.join(cols)}) VALUES ({', '.join('%(' + c + ')s' for c in cols)}) "
         f"ON CONFLICT (s3_key) DO UPDATE SET {upd}")
    with dbconn.connect("landco_loader") as c:
        # originals first, so duplicate_of always points at a row that exists
        for r in sorted(rows, key=lambda r: r["duplicate_of"] is not None):
            c.execute(q, r)
        n = c.execute("SELECT count(*), count(duplicate_of) FROM deeds.scan_file").fetchone()
    print("in table:", n[0], "files,", n[1], "duplicates")


if __name__ == "__main__":
    main()
