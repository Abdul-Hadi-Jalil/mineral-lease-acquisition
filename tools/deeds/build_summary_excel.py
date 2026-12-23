"""Excel of the AI deed summaries for the client (one row per scanned document), from deeds.instrument (008).

Runs on the laptop through the database tunnel, as landco_readonly. Names come from the county records.
Usage (from the code folder, tunnel open):
  uv run --no-project --python 3.12 --with "psycopg[binary]" --with openpyxl python \
      tools/deeds/build_summary_excel.py --county-fips 101 --out "..\\Client outgoing files\\Deed_AI_Summaries_Keith.xlsx"
"""
import argparse
import pathlib
import sys

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "db" / "loader"))
import dbconn  # noqa: E402

FONT, BOLD = Font(name="Arial", size=10), Font(name="Arial", size=10, bold=True)
HEAD_FILL = PatternFill("solid", fgColor="DEEAF6")
RES_FILL = PatternFill("solid", fgColor="FCE4D6")      # mineral reservation
WRAP = Alignment(wrap_text=True, vertical="top")

QUERY = """
SELECT i.instrument_no, i.filing_date, coalesce(i.type_name, i.type_code),
       (SELECT string_agg(DISTINCT l.section || '-' || l.township || '-' || l.range, ', ')
          FROM deeds.legal l WHERE l.county_fips = i.county_fips AND l.instrument_no = i.instrument_no
           AND l.section IS NOT NULL),
       (SELECT string_agg(p.name, '; ' ORDER BY p.position) FROM deeds.party p
         WHERE p.county_fips = i.county_fips AND p.instrument_no = i.instrument_no AND p.role = 'grantor'),
       (SELECT string_agg(p.name, '; ' ORDER BY p.position) FROM deeds.party p
         WHERE p.county_fips = i.county_fips AND p.instrument_no = i.instrument_no AND p.role = 'grantee'),
       i.ai_summary, i.mineral_reservation, i.ai_details, i.needs_review
FROM deeds.instrument i
WHERE i.county_fips = %s AND i.ai_summary IS NOT NULL
ORDER BY i.filing_date, i.instrument_no
"""

COLS = [("Instrument no.", 14), ("Filed", 11), ("Document type", 22), ("Sections (S-T-R)", 22),
        ("Grantor(s)", 28), ("Grantee(s)", 28), ("AI summary", 70), ("Mineral reservation", 12),
        ("Reservation wording (as written)", 60), ("Share", 10), ("Reserved by / in favor of", 28),
        ("How long", 22), ("Standard 'subject to' wording", 40), ("Needs a person to check", 12),
        ("Why", 40)]


def sheet(ws, rows, title):
    ws.append([title]); ws["A1"].font = Font(name="Arial", size=12, bold=True)
    ws.append(["AI-written summaries of the scanned county records. Always check the original document "
               "before relying on a row."]); ws["A2"].font = FONT
    ws.append([c for c, _ in COLS])
    for i, (_, w) in enumerate(COLS, 1):
        cell = ws.cell(3, i); cell.font, cell.fill, cell.alignment = BOLD, HEAD_FILL, WRAP
        ws.column_dimensions[get_column_letter(i)].width = w
    for r in rows:
        ws.append(r)
        n = ws.max_row
        for i in range(1, len(COLS) + 1):
            c = ws.cell(n, i); c.font, c.alignment = FONT, WRAP
            if r[7] == "Yes":
                c.fill = RES_FILL
        ws.cell(n, 2).number_format = "dd-mmm-yyyy"
    ws.freeze_panes = "B4"
    ws.auto_filter.ref = f"A3:{get_column_letter(len(COLS))}{max(ws.max_row, 3)}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--county-fips", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    with dbconn.connect("landco_readonly") as c:
        data = c.execute(QUERY, (a.county_fips,)).fetchall()
        county = c.execute("SELECT initcap(name) FROM meta.county WHERE county_fips=%s", (a.county_fips,)).fetchone()[0]
    rows = []
    for inst, filed, typ, strs, gor, gee, summ, res, det, review in data:
        rs = det.get("reservations") or []
        j = lambda k: "\n\n".join(x.get(k) or "" for x in rs if x.get(k))
        rows.append([inst, filed, typ, strs or "", gor or "", gee or "", summ, res, j("wording"), j("share"),
                     j("reserved_by"), j("duration"), det.get("general_exceptions") or "",
                     "Yes" if review else "No", det.get("review_reason") or ""])
    wb = Workbook()
    s = wb.active; s.title = "Summary"
    s.append([f"{county} County – AI summaries of recorded documents"]); s["A1"].font = Font(name="Arial", size=12, bold=True)
    stats = [("Documents summarized", len(rows)),
             ("With a mineral reservation", sum(r[7] == "Yes" for r in rows)),
             ("No mineral reservation", sum(r[7] == "No" for r in rows)),
             ("Unclear", sum(r[7] == "Unclear" for r in rows)),
             ("Need a person to check", sum(r[13] == "Yes" for r in rows))]
    for k, v in stats:
        s.append([k, v])
    for row in s.iter_rows(min_row=2):
        for cell in row:
            cell.font = FONT
    s.append([]); s.append(["Sheets: 'Mineral reservations' = only the documents with a reservation; "
                            "'All documents' = every summarized document. Orange rows have a mineral reservation."])
    s.cell(s.max_row, 1).font = FONT
    s.column_dimensions["A"].width = 34; s.column_dimensions["B"].width = 10
    sheet(wb.create_sheet("Mineral reservations"), [r for r in rows if r[7] == "Yes"],
          "Documents with a mineral reservation")
    sheet(wb.create_sheet("All documents"), rows, "All summarized documents")
    wb.save(a.out)
    print(f"saved {a.out}: " + ", ".join(f"{k} {v}" for k, v in stats))


if __name__ == "__main__":
    main()
