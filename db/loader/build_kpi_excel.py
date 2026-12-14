"""Short client KPI workbook: 2 sheets, no charts.
  1. Key numbers
  2. Top 10 owner groups (public county tax-roll names)

usage: python build_kpi_excel.py <output.xlsx>   (SSM tunnel open)
"""
import sys

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

import build_insights_excel as B
import dbconn

# private owner groups only (groups made only of government / church owners are left out)
TOP = """
SELECT g.label, g.owner_count, g.parcel_count, round(g.total_acres),
       (SELECT string_agg(DISTINCT c.name, ', ') FROM core.owner_group_member m
         JOIN core.parcel_owner x ON x.owner_id = m.owner_id AND x.active
         JOIN core.parcel p USING (parcel_uid) JOIN meta.county c USING (county_fips) WHERE m.group_id = g.group_id),
       (SELECT string_agg(t || ' ' || n, ', ' ORDER BY n DESC) FROM (SELECT o.owner_type t, count(*) n
         FROM core.owner_group_member m JOIN core.owner o USING (owner_id) WHERE m.group_id = g.group_id GROUP BY 1) z),
       concat_ws(' ', d.first_name, d.middle_name, d.last_name, d.suffix), g.decision_maker_score, d.mail_state
FROM core.owner_group g LEFT JOIN core.owner d ON d.owner_id = g.decision_maker_owner_id
WHERE EXISTS (SELECT 1 FROM core.owner_group_member m JOIN core.owner o USING (owner_id)
              WHERE m.group_id = g.group_id AND o.owner_type NOT IN ('government', 'church'))
ORDER BY g.total_acres DESC NULLS LAST LIMIT 10"""
GOV ="""SELECT count(*), round(sum(coalesce(p.acres_deeded, p.acres_gis, 0))) FROM core.parcel p
WHERE EXISTS (SELECT 1 FROM core.parcel_owner x JOIN core.owner o USING (owner_id)
      WHERE x.parcel_uid = p.parcel_uid AND x.active AND x.capacity <> 'c_o' AND o.owner_type = 'government')"""


def main(out):
    with dbconn.connect("landco_readonly") as c:
        k = c.execute(B.Q["kpi"]).fetchone()
        a = c.execute(B.Q["absentee"]).fetchone()
        conc = dict((r[0], r[2]) for r in c.execute(B.Q["concentration"]))
        top = c.execute(TOP).fetchall()
        gov_parcels, gov_acres = c.execute(GOV).fetchone()
    (parcels, shaped, acres, value, owners, persons, entities, distinct, groups, multi, with_dm,
     co_parcels, review, buildings) = k
    out_parcels, out_acres = a[0], a[1]

    F = lambda **kw: Font(**{"name": "Arial", "size": 11, **kw})
    blue = "1F4E79"
    thin = Side(style="thin", color="BFBFBF")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    hdr = PatternFill("solid", fgColor=blue)
    val_fill = PatternFill("solid", fgColor="DEEAF6")

    wb = Workbook()
    ws = wb.active
    ws.title = "Key numbers"
    ws.sheet_view.showGridLines = False
    ws["A1"] = "LandCo land & ownership - Keith and Arthur counties"
    ws["A1"].font = F(bold=True, size=14, color=blue)
    rows = [
        ("Parcels", parcels, "pieces of land on the county records"),
        ("Total acres", acres, "Keith + Arthur"),
        ("Owner records", owners, f"{persons:,} people and {entities:,} trusts, LLCs, companies and others"),
        ("Owner groups", groups, "families, households, or a person + their trust/LLC - one Lead each in Close"),
        ("Groups with a likely decision maker", with_dm, "the person to call first in each group"),
        ("Land held by the top 25 groups", f"{conc['Top 25 groups']}%", "of all acres"),
        ("Land held by the top 100 groups", f"{conc['Top 100 groups']}%", "of all acres"),
        ("Parcels with all owners outside Nebraska", out_parcels, f"{out_acres:,.0f} acres - absentee owners"),
        ("Government-owned land (acres)", gov_acres, f"{gov_parcels:,} parcels - state, power/irrigation districts, etc."),
        ("Parcels on the map", shaped, f"{100 * shaped / parcels:.0f}% of parcels have a map shape"),
    ]
    for i, h in enumerate(("Key number", "Value", "What it means"), 1):
        c_ = ws.cell(3, i, h)
        c_.font, c_.fill, c_.border = F(bold=True, color="FFFFFF"), hdr, border
    for r, (label, v, note) in enumerate(rows, 4):
        a_, b_, c_ = ws.cell(r, 1, label), ws.cell(r, 2, v if isinstance(v, str) else float(v)), ws.cell(r, 3, note)
        a_.font, b_.font, c_.font = F(), F(bold=True, size=12), F(color="595959")
        b_.fill, b_.number_format = val_fill, "#,##0"
        b_.alignment = Alignment(horizontal="right")
        for x in (a_, b_, c_):
            x.border = border
    ws.column_dimensions["A"].width, ws.column_dimensions["B"].width, ws.column_dimensions["C"].width = 42, 14, 72

    ws = wb.create_sheet("Top 10 owner groups")
    ws.sheet_view.showGridLines = False
    ws["A1"] = "Top 10 private owner groups by acres"
    ws["A1"].font = F(bold=True, size=14, color=blue)
    ws["A2"] = ("A group = people and companies that belong together (family, trust, LLC). Government land is left out. "
                "Names are from public county tax rolls - please keep inside the company.")
    ws["A2"].font = F(italic=True, size=9, color="7F7F7F")
    heads = ("#", "Group", "Names in group", "Parcels", "Acres", "Counties", "Made of", "Likely decision maker")
    for i, h in enumerate(heads, 1):
        c_ = ws.cell(4, i, h)
        c_.font, c_.fill, c_.border = F(bold=True, color="FFFFFF"), hdr, border
        c_.alignment = Alignment(wrap_text=True, vertical="center")
    for n, (label, owners_n, parcels_n, acres_n, counties, made_of, dm, _score, _st) in enumerate(top, 1):
        vals = (n, label, owners_n, parcels_n, float(acres_n or 0), counties, made_of, dm or "(no person named - research needed)")
        for i, v in enumerate(vals, 1):
            c_ = ws.cell(4 + n, i, v)
            c_.font, c_.border = F(), border
            c_.alignment = Alignment(wrap_text=True, vertical="top")
            if i in (3, 4, 5):
                c_.number_format = "#,##0"
    for col, w in zip("ABCDEFGH", (5, 28, 10, 10, 12, 16, 32, 28)):
        ws.column_dimensions[col].width = w

    wb.save(out)
    print("saved", out, wb.sheetnames)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "LandCo_Data_Insights.xlsx")
