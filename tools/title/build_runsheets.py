"""Phase A runsheets: per section of the Prospect C buy area, the chain of recorded documents from the tract index
(deeds.tract_index_row) in date order, plus a first dormant-mineral screen. No AI, no database changes.

Output: one Excel workbook (internal working file) with
  Summary  one row per section: prospect/tier, index lines, flagged lines, first/last filing, mineral documents,
           last mineral activity, years since, dormant screen
  Lines    every index line of those sections, in date order, with its kind group and flags
The dormant screen is a first filter only (Neb. Rev. Stat. 57-229: a severed mineral interest is abandoned unless
its RECORD OWNER publicly exercised it within the 23 years before the surface owner's suit – a recorded
conveyance/lease/mortgage of the interest, production, or a recorded verified claim). From the index alone we do
not yet know who owns which minerals, so "candidate" means: minerals were severed in the section and no
mineral-type document was filed on it in the last 23 years. Phase B (reading the documents) confirms or clears it.

Usage (from the code folder, tunnel open):
  uv run --no-project --python 3.12 --with "psycopg[binary]" --with openpyxl python tools/title/build_runsheets.py \
      --run full-20261230 --out <path>.xlsx
"""
import argparse
import datetime as dt
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "db" / "loader"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import dbconn  # noqa: E402
from load_tract_index import kind  # noqa: E402
from openpyxl import Workbook  # noqa: E402
from openpyxl.styles import Font, PatternFill  # noqa: E402

MINERAL_KINDS = {"mdeed", "claim", "lease", "rel", "asg"}  # documents that act on minerals / oil and gas
DORMANT_YEARS = 23

SQL = """
WITH area AS (
    SELECT DISTINCT ON (p.county_fips, p.township, p.range, p.section)
           p.county_fips, p.township, p.range, p.section, a.prospect, a.tier
    FROM gis.area_of_interest a JOIN core.parcel p ON ST_Intersects(p.geom, a.geom)
    WHERE a.kind = 'prospect' AND p.county_fips IN ('101', '005') AND p.section IS NOT NULL
    ORDER BY p.county_fips, p.township, p.range, p.section, a.tier)
SELECT a.county_fips, a.prospect, a.tier, a.township, a.range, a.section,
       t.page_no, t.line_no, t.s3_key, t.tract, t.instrument_type, t.book, t.page, t.instrument_date,
       t.filing_date, t.filing_date_raw, t.grantor, t.grantee, t.remarks, t.agree, t.flags
FROM area a
LEFT JOIN deeds.tract_index_row t
       ON t.run_label = %s AND t.county = CASE a.county_fips WHEN '101' THEN 'keith' ELSE 'arthur' END
      AND t.township = a.township || 'N' AND t.range = a.range || 'W' AND t.section = a.section
ORDER BY a.county_fips, a.township, a.range, a.section, t.filing_date NULLS LAST, t.s3_key, t.page_no, t.line_no
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    with dbconn.connect("landco_readonly") as c:
        cur = c.execute(SQL, (a.run,))
        cols = [d.name for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    today = dt.date.today()
    secs = {}
    for r in rows:
        k = (r["county_fips"], r["township"], r["range"], r["section"])
        s = secs.setdefault(k, {"prospect": r["prospect"], "tier": r["tier"], "lines": []})
        if r["page_no"] is not None:
            r["kind"] = kind(r["instrument_type"])
            s["lines"].append(r)
    wb = Workbook()
    sm = wb.active
    sm.title = "Summary"
    head = ["County", "Section", "Township", "Range", "Prospect", "Tier", "Index lines", "Flagged lines",
            "First filing", "Last filing", "Mineral documents", "Last mineral document", "Years since",
            "Minerals severed?", "Dormant screen", "Note"]
    sm.append(head)
    ln = wb.create_sheet("Lines")
    ln.append(["County", "Section", "Township", "Range", "Filed", "Filed (as written)", "Signed", "Kind",
               "Kind group", "Book", "Page", "From", "To", "Land (tract)", "Remarks", "Reads agree", "Flags",
               "Index file", "Index page", "Line"])
    stats = {"sections": 0, "no_index": 0, "candidate": 0}
    for (fips, twp, rng, sec), s in sorted(secs.items()):
        county = "Keith" if fips == "101" else "Arthur"
        L = s["lines"]
        stats["sections"] += 1
        dates = [x["filing_date"] for x in L if x["filing_date"]]
        mins = [x for x in L if x["kind"] in MINERAL_KINDS]
        mdates = [x["filing_date"] for x in mins if x["filing_date"]]
        last_m = max(mdates) if mdates else None
        years = round((today - last_m).days / 365.25, 1) if last_m else None
        severed = any(x["kind"] == "mdeed" or "reserv" in (x["remarks"] or "").lower()
                      or "mineral" in (x["remarks"] or "").lower() for x in L)
        if not L:
            screen, note = "No index", "Index pages for this section not received or not read"
            stats["no_index"] += 1
        elif not severed:
            screen, note = "No severance seen", "No mineral deed or reservation in the index"
        elif years is None or years > DORMANT_YEARS:
            screen, note = "Candidate", f"Minerals severed; no mineral document filed in the last {DORMANT_YEARS} years"
            stats["candidate"] += 1
        else:
            screen, note = "Active", f"Mineral document filed {years} years ago"
        sm.append([county, sec, f"{twp}N", f"{rng}W", s["prospect"], s["tier"], len(L),
                   sum(1 for x in L if not x["agree"]), min(dates) if dates else None,
                   max(dates) if dates else None, len(mins), last_m, years, "Yes" if severed else "No",
                   screen, note])
        if screen == "Candidate":
            for cell in sm[sm.max_row]:
                cell.fill = PatternFill("solid", fgColor="FFF2CC")
        for x in L:
            ln.append([county, sec, f"{twp}N", f"{rng}W", x["filing_date"], x["filing_date_raw"], x["instrument_date"],
                       x["instrument_type"], x["kind"], x["book"], x["page"], x["grantor"], x["grantee"], x["tract"],
                       x["remarks"], "Yes" if x["agree"] else "No", ", ".join(x["flags"] or []),
                       x["s3_key"].rsplit("/", 1)[-1], x["page_no"], x["line_no"]])
    for ws in (sm, ln):
        for cell in ws[1]:
            cell.font = Font(name="Arial", bold=True)
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
        for col in ws.columns:
            ws.column_dimensions[col[0].column_letter].width = min(40, max(10, len(str(col[0].value)) + 4))
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                if isinstance(cell.value, dt.date):
                    cell.number_format = "yyyy-mm-dd"
    wb.save(a.out)
    print(stats, "lines:", sum(len(s["lines"]) for s in secs.values()), "->", a.out)


if __name__ == "__main__":
    main()
