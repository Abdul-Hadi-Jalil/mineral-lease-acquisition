"""Load the client's Keith tract index sheet (county computer index printouts, 1989 onward) into deeds.tract_index_row.

The handwritten Keith tract index ends around 2005, when the county moved to its computer system. The client's
sheet covers 1989 to today. To add the later years without counting a document twice, a sheet row is loaded only
when it was filed AFTER the last filing date on that section's handwritten index (from --index-runs). A section with
no handwritten index lines gets every sheet row.

Each sheet row becomes one tract_index_row: s3_key = the sheet's scan_file key, page_no = the sheet row number,
line_no = 1, read1 = the sheet row as JSON, read2 empty, flags {client_sheet}. The county's short document codes
(WD, MIND, SCMI, O&G ...) are written out in words, so the runsheet builder classifies them the same way as the
handwritten index. Safe to re-run: the rows of --run are replaced.

Usage (from the code folder, tunnel open):
  uv run --no-project --python 3.12 --with "psycopg[binary]" --with openpyxl python tools/title/load_keith_sheet.py \
      --xlsx PATH --run keith-sheet-20261228 --index-runs full-20261230 [--dry-run]
"""
import argparse
import collections
import datetime as dt
import json
import pathlib
import sys

import openpyxl

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "db" / "loader"))
import dbconn  # noqa: E402
from psycopg.types.json import Jsonb  # noqa: E402

SHEET_KEY = "county-scans/keith/received-2026-12-28/Keith County Tract Index Master.xlsx"
LATEST_INDEX_YEAR = 2008  # handwritten index dates after this are misreads, not a later end of the index

CODES = {  # county computer index codes -> words (only the ones that matter for mineral title are exact)
    "WD": "Warranty Deed", "QCD": "Quit Claim Deed", "CWD": "Corporation Warranty Deed", "JTD": "Joint Tenancy Deed",
    "SPWD": "Special Warranty Deed", "CRWD": "Corrective Warranty Deed", "TD": "Trustee's Deed",
    "TRD": "Trustee's Deed", "PRD": "Personal Representative's Deed", "DEED": "Deed", "CNVY": "Conveyance",
    "MIND": "Mineral Deed", "MDOD": "Mineral Deed of Distribution", "DOD": "Deed of Distribution",
    "SCMI": "Statement of Claim of Mineral Interest", "O&G": "Oil and Gas Lease",
    "AOGL": "Assignment of Oil and Gas Lease", "RLS": "Release", "ASSI": "Assignment", "AFF": "Affidavit",
    "DOT": "Deed of Trust", "MODDOT": "Modification of Deed of Trust", "MOR": "Mortgage",
    "DOR": "Deed of Reconveyance", "PDOR": "Partial Deed of Reconveyance", "ROM": "Release of Mortgage",
    "EAS": "Easement", "TERM": "Termination", "DC": "Death Certificate", "CERT": "Certificate",
    "ADC": "Affidavit of Death", "SUR": "Survey", "PLAT": "Plat", "AGMT": "Agreement", "SOT": "Successor Trustee",
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--xlsx", required=True)
    ap.add_argument("--run", required=True)
    ap.add_argument("--index-runs", nargs="+", required=True, help="handwritten index runs that set each section's end")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    ws = openpyxl.load_workbook(a.xlsx, read_only=True)["Master Index"]
    it = ws.iter_rows(values_only=True)
    hdr = next(it)
    rows = [(i, dict(zip(hdr, r))) for i, r in enumerate(it, 2)]

    with dbconn.connect() as c:
        end = {(t, r, s): d for t, r, s, d in c.execute(
            """SELECT township, "range", section, max(filing_date) FROM deeds.tract_index_row
               WHERE county = 'keith' AND run_label = ANY(%s) AND section IS NOT NULL
                 AND filing_date <= make_date(%s, 12, 31)
               GROUP BY 1, 2, 3""", (a.index_runs, LATEST_INDEX_YEAR))}
        twp_with_index = {(t, r) for t, r, _s in end}

        out, skip = [], collections.Counter()
        for n, d in rows:
            t, r, s, rec = d.get("Township"), d.get("Range"), d.get("Section"), d.get("Recorded")
            if not (t and r and isinstance(s, int) and 1 <= s <= 36):
                skip["no section"] += 1
                continue
            if not isinstance(rec, dt.datetime):
                skip["no filing date"] += 1
                continue
            last = end.get((t, r, s))
            if last and rec.date() <= last:
                skip["already on handwritten index"] += 1
                continue
            code = (d.get("Type") or "").strip().upper()
            words = CODES.get(code)
            out.append(dict(
                s3_key=SHEET_KEY, page_no=n, line_no=1, county="keith", township=t, range=r, section=s,
                tract=d.get("Legal (quarter)"), instrument_type=f"{words} ({code})" if words else code or None,
                book=str(d["Volume"]) if d.get("Volume") is not None else None,
                page=str(d["Page"]) if d.get("Page") not in (None, 0) else None,
                filing_date=rec.date(), filing_date_raw=rec.date().isoformat(),
                grantor=d.get("Grantor"), grantee=d.get("Grantee"),
                remarks="; ".join(x for x in (d.get("Remarks"), f"instrument {d['Instrument']}" if d.get("Instrument") else None) if x) or None,
                read1=Jsonb(json.loads(json.dumps(d, default=str))),
                flags=["client_sheet"] + ([] if (t, r) in twp_with_index else ["no_handwritten_index"]),
            ))

        per = collections.Counter((o["township"], o["range"]) for o in out)
        print("sheet rows", len(rows), "to load", len(out), "skipped", dict(skip))
        for k in sorted(per):
            print("  ", *k, per[k], "" if k in twp_with_index else "(no handwritten index)")
        if a.dry_run:
            return
        c.execute("DELETE FROM deeds.tract_index_row WHERE run_label = %s", (a.run,))
        cols = ["s3_key", "page_no", "line_no", "county", "township", "range", "section", "tract", "instrument_type",
                "book", "page", "filing_date", "filing_date_raw", "grantor", "grantee", "remarks", "read1", "flags"]
        with c.cursor() as cur:
            cur.executemany(
                f"""INSERT INTO deeds.tract_index_row ({", ".join('"range"' if x == "range" else x for x in cols)},
                    agree, model, run_label) VALUES ({", ".join(["%s"] * len(cols))}, NULL, 'client sheet', %s)""",
                [[o[x] for x in cols] + [a.run] for o in out])
        c.commit()
        print("loaded", len(out), "rows as", a.run)


if __name__ == "__main__":
    main()
