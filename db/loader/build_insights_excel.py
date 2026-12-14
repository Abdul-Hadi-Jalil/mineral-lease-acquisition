"""Client insights workbook: KPIs and patterns from the database (not the raw data).

usage: python build_insights_excel.py <output.xlsx>
Only aggregated numbers, except the 'Top owner groups' sheet which lists group names
(public county tax-roll names). Run with the SSM tunnel open.
"""
import datetime as dt
import sys

from openpyxl import Workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

import dbconn

BLUE = "1F4E79"
F = lambda **k: Font(**{"name": "Arial", "size": 10, **k})
HDR = PatternFill("solid", fgColor=BLUE)
KPI_FILL = PatternFill("solid", fgColor="DEEAF6")
thin = Side(style="thin", color="BFBFBF")
BORDER = Border(left=thin, right=thin, top=thin, bottom=thin)
WRAP = Alignment(wrap_text=True, vertical="top")

ACRES = "coalesce(p.acres_deeded, p.acres_gis, 0)"
# active ownership (c/o excluded)
OWN = "core.parcel_owner x JOIN core.parcel p USING (parcel_uid)"

Q = {}
Q["kpi"] = f"""
SELECT
 (SELECT count(*) FROM core.parcel),
 (SELECT count(*) FROM core.parcel WHERE geom IS NOT NULL),
 (SELECT round(sum({ACRES})) FROM core.parcel p),
 (SELECT round(sum(total_value)) FROM core.parcel),
 (SELECT count(*) FROM core.owner),
 (SELECT count(*) FROM core.owner WHERE owner_type = 'person'),
 (SELECT count(*) FROM core.owner WHERE owner_type <> 'person'),
 (SELECT count(DISTINCT canonical_owner_id) FROM core.owner),
 (SELECT count(*) FROM core.owner_group),
 (SELECT count(*) FROM core.owner_group WHERE owner_count > 1),
 (SELECT count(*) FROM core.owner_group WHERE decision_maker_owner_id IS NOT NULL),
 (SELECT count(DISTINCT parcel_uid) FROM core.parcel_owner WHERE capacity = 'c_o' AND active),
 (SELECT count(*) FROM match.candidate WHERE status = 'needs_review'),
 (SELECT count(*) FROM core.parcel_building)
"""
# parcels where every owner (not c/o) mails from outside Nebraska
Q["absentee"] = f"""
WITH s AS (SELECT p.parcel_uid, max({ACRES}) acres,
                  bool_and(o.mail_state IS NOT NULL AND o.mail_state <> 'NE') all_out,
                  bool_and(o.owner_type <> 'person') all_entity
           FROM {OWN} JOIN core.owner o USING (owner_id)
           WHERE x.active AND x.capacity <> 'c_o' GROUP BY 1)
SELECT count(*) FILTER (WHERE all_out), round(sum(acres) FILTER (WHERE all_out)),
       count(*) FILTER (WHERE all_entity), round(sum(acres) FILTER (WHERE all_entity)),
       round(sum(acres)) FROM s"""
Q["types"] = f"""
WITH d AS (SELECT DISTINCT o.owner_type, p.parcel_uid, {ACRES} acres
           FROM {OWN} JOIN core.owner o USING (owner_id) WHERE x.active AND x.capacity <> 'c_o')
SELECT t.owner_type, t.owners, count(d.parcel_uid), round(coalesce(sum(d.acres),0))
FROM (SELECT owner_type, count(*) owners FROM core.owner GROUP BY 1) t
LEFT JOIN d USING (owner_type) GROUP BY 1, 2 ORDER BY 4 DESC"""
Q["roles"] = """SELECT capacity, count(*), count(DISTINCT parcel_uid), count(DISTINCT owner_id)
FROM core.parcel_owner WHERE active GROUP BY 1 ORDER BY 2 DESC"""
Q["group_sizes"] = """
SELECT CASE WHEN owner_count = 1 THEN '1 owner' WHEN owner_count = 2 THEN '2 owners'
            WHEN owner_count <= 5 THEN '3-5 owners' WHEN owner_count <= 10 THEN '6-10 owners'
            ELSE '11+ owners' END b, min(owner_count) o,
       count(*), sum(parcel_count), round(sum(total_acres))
FROM core.owner_group GROUP BY 1 ORDER BY 2"""
Q["top_groups"] = """
SELECT g.label, g.owner_count, g.parcel_count, round(g.total_acres),
       (SELECT string_agg(DISTINCT c.name, ', ') FROM core.owner_group_member m
         JOIN core.parcel_owner x ON x.owner_id = m.owner_id AND x.active
         JOIN core.parcel p USING (parcel_uid) JOIN meta.county c USING (county_fips) WHERE m.group_id = g.group_id),
       (SELECT string_agg(t || ' ' || n, ', ' ORDER BY n DESC) FROM (SELECT o.owner_type t, count(*) n
         FROM core.owner_group_member m JOIN core.owner o USING (owner_id) WHERE m.group_id = g.group_id GROUP BY 1) z),
       d.name_norm, g.decision_maker_score, d.mail_state
FROM core.owner_group g LEFT JOIN core.owner d ON d.owner_id = g.decision_maker_owner_id
ORDER BY g.total_acres DESC NULLS LAST LIMIT 25"""
Q["concentration"] = """
WITH r AS (SELECT total_acres, row_number() OVER (ORDER BY total_acres DESC NULLS LAST) rn FROM core.owner_group),
t AS (SELECT sum(total_acres) tot FROM r)
SELECT 'Top ' || n || ' groups', round(sum(total_acres) FILTER (WHERE rn <= n)),
       round(100 * sum(total_acres) FILTER (WHERE rn <= n) / max(t.tot), 1)
FROM r, t, unnest(ARRAY[10, 25, 50, 100, 250, 500, 1000]) n GROUP BY n ORDER BY n"""
Q["states"] = f"""
WITH d AS (SELECT DISTINCT coalesce(o.mail_state, '?') st, o.owner_id, p.parcel_uid, {ACRES} acres
           FROM {OWN} JOIN core.owner o USING (owner_id) WHERE x.active AND x.capacity <> 'c_o')
SELECT st, count(DISTINCT owner_id), count(DISTINCT parcel_uid),
       (SELECT round(sum(acres)) FROM (SELECT DISTINCT parcel_uid, acres FROM d d2 WHERE d2.st = d.st) z)
FROM d GROUP BY 1 ORDER BY 2 DESC LIMIT 15"""
Q["cities"] = """SELECT mail_city, count(*) FROM core.owner WHERE mail_state = 'NE' AND mail_city IS NOT NULL
GROUP BY 1 ORDER BY 2 DESC LIMIT 12"""
Q["plss"] = f"""
SELECT 'T' || township || 'N R' || range || 'W', count(*), round(sum({ACRES})), round(sum(p.total_value)),
       count(DISTINCT s.group_id),
       round(100 * max(ga.a) / nullif(sum({ACRES}), 0), 1)
FROM core.parcel p JOIN core.v_parcel_owner_summary s USING (parcel_uid)
LEFT JOIN LATERAL (SELECT max(a) a FROM (SELECT s2.group_id, sum(coalesce(p2.acres_deeded, p2.acres_gis, 0)) a
      FROM core.parcel p2 JOIN core.v_parcel_owner_summary s2 USING (parcel_uid)
      WHERE p2.township = p.township AND p2.range = p.range GROUP BY 1) q) ga ON true
WHERE p.township > 0 AND p.range > 0
GROUP BY p.township, p.range HAVING sum({ACRES}) > 5000 ORDER BY 6 DESC LIMIT 20"""
Q["irrigation"] = f"""SELECT coalesce(nullif(irrigation_type, ''), '(not stated)'), count(*), round(sum({ACRES}))
FROM core.parcel p GROUP BY 1 ORDER BY 3 DESC LIMIT 10"""
Q["sizes"] = f"""
SELECT CASE WHEN a < 1 THEN 'under 1 acre (town lots)' WHEN a < 40 THEN '1-39 acres' WHEN a < 160 THEN '40-159 acres'
            WHEN a < 320 THEN '160-319 acres (quarter+)' WHEN a < 640 THEN '320-639 acres (half section+)'
            ELSE '640+ acres (section+)' END, min(a), count(*), round(sum(a))
FROM (SELECT {ACRES} a FROM core.parcel p) z GROUP BY 1 ORDER BY 2"""
Q["sales"] = f"""SELECT extract(year FROM last_sale_date)::int, count(*), round(sum({ACRES}))
FROM core.parcel p WHERE last_sale_date >= date '2011-01-01' AND last_sale_date <= current_date
GROUP BY 1 ORDER BY 1"""
Q["quality"] = """
SELECT c.name, count(*), count(*) FILTER (WHERE in_gis_export AND in_tax_roll),
       count(*) FILTER (WHERE in_gis_export AND NOT in_tax_roll), count(*) FILTER (WHERE geom IS NOT NULL),
       round(100.0 * count(*) FILTER (WHERE geom IS NOT NULL) / count(*), 1)
FROM core.parcel JOIN meta.county c USING (county_fips) GROUP BY 1 ORDER BY 1"""
Q["review"] = """SELECT link_type, count(*) FROM match.candidate WHERE status = 'needs_review' GROUP BY 1 ORDER BY 2 DESC"""


def table(ws, r, headers, rows, widths=None, note=None):
    if note:
        ws.cell(r, 1, note).font = F(italic=True, color="595959")
        r += 1
    for i, h in enumerate(headers, 1):
        c = ws.cell(r, i, h)
        c.font, c.fill, c.border, c.alignment = F(bold=True, color="FFFFFF"), HDR, BORDER, WRAP
    first = r + 1
    for row in rows:
        r += 1
        for i, v in enumerate(row, 1):
            if hasattr(v, "is_integer") or type(v).__name__ == "Decimal":
                v = float(v)
            c = ws.cell(r, i, v)
            c.font, c.border, c.alignment = F(), BORDER, WRAP
            if isinstance(v, (int, float)) and i > 1:
                c.number_format = "#,##0.###" if isinstance(v, float) and not float(v).is_integer() else "#,##0"
    if widths:
        for i, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(i)].width = max(ws.column_dimensions[get_column_letter(i)].width or 0, w)
    return first, r


def chart(ws, title, cat_col, val_col, first, last, anchor, horizontal=True, y_title=None, h=7.5, w=16):
    ch = BarChart()
    ch.type = "bar" if horizontal else "col"
    ch.title, ch.style, ch.legend = title, 2, None
    ch.y_axis.title = y_title
    ch.y_axis.majorGridlines = None
    data = Reference(ws, min_col=val_col, min_row=first - 1, max_row=last)
    cats = Reference(ws, min_col=cat_col, min_row=first, max_row=last)
    ch.add_data(data, titles_from_data=True)
    ch.set_categories(cats)
    s = ch.series[0]
    s.graphicalProperties.solidFill = BLUE
    s.graphicalProperties.line.solidFill = BLUE
    ch.gapWidth = 60
    if horizontal:
        ch.x_axis.scaling.orientation = "maxMin"   # biggest at the top
    ch.height, ch.width = h, w
    ws.add_chart(ch, anchor)


def head(ws, title, what, use):
    ws["A1"] = title
    ws["A1"].font = F(bold=True, size=14, color=BLUE)
    ws["A2"] = "What it shows: " + what
    ws["A3"] = "How to use it: " + use
    for a in ("A2", "A3"):
        ws[a].font = F(color="404040")
    ws.sheet_view.showGridLines = False
    return 5


def main(out):
    with dbconn.connect("landco_readonly") as c:
        R = {k: c.execute(q).fetchall() for k, q in Q.items()}

    (parcels, shaped, acres, value, owners, persons, entities, distinct, groups, multi, with_dm, co_parcels,
     review, buildings) = R["kpi"][0]
    out_parcels, out_acres, ent_parcels, ent_acres, owned_acres = R["absentee"][0]

    wb = Workbook()
    # ------------------------------------------------------------ 1 Summary
    ws = wb.active
    ws.title = "Summary"
    r = head(ws, "LandCo land & ownership - Keith and Arthur counties",
             "the headline numbers from the county tax rolls, parcel exports and state parcel map, after cleaning and grouping.",
             "a quick picture of the area: how much land, how many owners, and how many real 'families' to contact.")
    ws["A4"] = f"Data as of {dt.date.today():%d %b %Y}. Tax amounts are not shown: the county still has to confirm what the tax field holds."
    ws["A4"].font = F(italic=True, size=9, color="7F7F7F")
    kpis = [
        ("LAND", None, None),
        ("Parcels", parcels, "Keith 10,419 + Arthur 1,140"),
        ("Total acres", acres, "deeded acres (map acres where deeded is missing)"),
        ("Total assessed value ($)", value, "county assessed value, all parcels"),
        ("Parcels with a map shape", shaped, f"{100*shaped/parcels:.0f}% - these show on the Felt map"),
        ("Buildings", buildings, "houses, barns and other improvements"),
        ("OWNERS", None, None),
        ("Owner records", owners, "each name at a mailing address"),
        ("  of which people", persons, f"{100*persons/owners:.0f}%"),
        ("  of which trusts / LLCs / companies / others", entities, f"{100*entities/owners:.0f}%"),
        ("Distinct people & entities", distinct, "after joining the same person written different ways"),
        ("GROUPS (families / households)", None, None),
        ("Owner groups", groups, "each group = one Lead in Close"),
        ("  groups with 2+ owners", multi, "families, couples, person + trust/LLC"),
        ("  groups with a likely decision maker", with_dm, "a person to call first, with the reasons stored"),
        ("  groups made only of companies / trusts", groups - with_dm, "need research to find the person behind them"),
        ("WHO TO REACH", None, None),
        ("Parcels where all owners live outside Nebraska", out_parcels, f"{out_acres:,.0f} acres - absentee owners"),
        ("Parcels with no person on the tax roll", ent_parcels,
         f"{ent_acres:,.0f} acres - only trusts, LLCs, companies or government"),
        ("Parcels with a 'care of' (C/O) contact", co_parcels, "someone else receives the tax mail - often the manager"),
        ("Owner links waiting for a person to check", review, "uncertain matches (see 'Data quality')"),
    ]
    for label, v, note in kpis:
        if v is None:
            ws.cell(r, 1, label).font = F(bold=True, color=BLUE, size=11)
            r += 1
            continue
        a, b, cc = ws.cell(r, 1, label), ws.cell(r, 2, float(v)), ws.cell(r, 3, note)
        a.font, b.font, cc.font = F(), F(bold=True, size=12), F(color="595959")
        b.number_format = "#,##0"
        for x in (a, b, cc):
            x.border = BORDER
        b.fill = KPI_FILL
        r += 1
    ws.column_dimensions["A"].width, ws.column_dimensions["B"].width, ws.column_dimensions["C"].width = 48, 16, 62

    # ------------------------------------------------------------ 2 Who owns the land
    ws = wb.create_sheet("Who owns the land")
    r = head(ws, "Who owns the land", "acres and parcels by type of owner, and the roles people have on a parcel.",
             "trusts and LLCs hide the real person - these need a lookup (title / Secretary of State) before calling.")
    f1, l1 = table(ws, r, ["Owner type", "Owners", "Parcels", "Acres"], R["types"], [26, 12, 12, 14])
    chart(ws, "Acres by owner type", 1, 4, f1, l1, "G5")
    r = l1 + 3
    labels = {"owner": "Owner (single)", "co_owner": "Co-owner", "c_o": "Care of (C/O)", "trustee": "Trustee",
              "other": "Named in a trust name"}
    table(ws, r, ["Role on the parcel", "Links", "Parcels", "Owners"],
          [(labels.get(a, a), b, cc, d) for a, b, cc, d in R["roles"]],
          note="Roles: how each person is named on the tax roll")

    # ------------------------------------------------------------ 3 Owner groups
    ws = wb.create_sheet("Owner groups")
    r = head(ws, "Owner groups (families, households, person + trust/LLC)",
             "how owners were joined into groups, and how much land each size of group holds.",
             "one group = one Lead in Close and one conversation. Big groups hold a lot of land through several names.")
    f1, l1 = table(ws, r, ["Group size", "(min)", "Groups", "Parcels", "Acres"], R["group_sizes"], [16, 6, 12, 12, 14])
    ws.column_dimensions["B"].hidden = True
    chart(ws, "Acres by group size", 1, 5, f1, l1, "H5")
    r = l1 + 3
    f2, l2 = table(ws, r, ["Largest groups", "Acres held", "% of all acres"], R["concentration"],
                   note="Concentration: how much of the land the biggest groups hold")
    chart(ws, "% of all acres held by the biggest groups", 1, 3, f2, l2, "H22", y_title="% of acres")

    # ------------------------------------------------------------ 4 Top owner groups
    ws = wb.create_sheet("Top owner groups")
    r = head(ws, "Top 25 owner groups by acres",
             "the groups that control the most land, with how many names, parcels and counties, and the likely decision maker.",
             "a first call list. Score = how likely this person decides (0-1); the reasons are stored per group.")
    ws["A4"] = "Names come from the public county tax rolls. Please keep this sheet inside the company."
    ws["A4"].font = F(italic=True, size=9, color="C00000")
    rows = [(i + 1,) + tuple(x) for i, x in enumerate(R["top_groups"])]
    table(ws, r, ["#", "Group", "Owners in group", "Parcels", "Acres", "Counties", "Made of",
                  "Likely decision maker", "Score", "Lives in"], rows,
          [5, 30, 10, 10, 12, 16, 34, 26, 8, 9])

    # ------------------------------------------------------------ 5 Where owners live
    ws = wb.create_sheet("Where owners live")
    r = head(ws, "Where owners live (mailing address)",
             "owners and land by the state of the mailing address, and the main Nebraska towns.",
             "out-of-state owners are absentee - mail and phone first; local owners can be met in person.")
    f1, l1 = table(ws, r, ["State", "Owners", "Parcels", "Acres"], R["states"], [10, 12, 12, 14])
    chart(ws, "Owners by state", 1, 2, f1, l1, "G5", h=9)
    r = l1 + 3
    f2, l2 = table(ws, r, ["Nebraska town", "Owners"], R["cities"], note="Top Nebraska towns")
    chart(ws, "Owners by Nebraska town", 1, 2, f2, l2, "G26", h=8)

    # ------------------------------------------------------------ 6 Land by area
    ws = wb.create_sheet("Land by area")
    r = head(ws, "Townships where one owner group holds the most land (top 20)",
             "for each township (about 23,000 acres), how many owner groups own land there and what % the biggest group holds.",
             "high % + few groups = one conversation covers a big block of land. Filter by lease boundary once received.")
    f1, l1 = table(ws, r, ["Township / range", "Parcels", "Acres", "Value ($)", "Owner groups", "Biggest group's % of acres"],
                   R["plss"], [18, 10, 12, 16, 14, 16])
    chart(ws, "Biggest group's % of the township", 1, 6, f1, l1, "I5", h=10, y_title="% of acres")

    # ------------------------------------------------------------ 7 Land use & sales
    ws = wb.create_sheet("Parcel sizes & sales")
    r = head(ws, "Parcel sizes and sales",
             "how big the parcels are, and how many parcels changed hands each year (last recorded sale).",
             "most acres sit in large tracts held by few owners; recent buyers are newer owners (simpler title). "
             + (lambda y: f"{y[0]} stands out: {y[1]:,} parcels / {float(y[2]):,.0f} acres last sold that year.")(
                 max(R["sales"], key=lambda s: s[2])))
    f2, l2 = table(ws, r, ["Parcel size", "(min)", "Parcels", "Acres"], R["sizes"], [30, 6, 10, 14])
    ws.column_dimensions["B"].hidden = True
    chart(ws, "Acres by parcel size", 1, 4, f2, l2, "G5", h=7)
    r = l2 + 3
    f3, l3 = table(ws, r, ["Year of last sale", "Parcels", "Acres"], [(str(a), b, cc) for a, b, cc in R["sales"]],
                   note="Last recorded sale per parcel, 2011 onwards")
    chart(ws, "Parcels sold per year (last recorded sale)", 1, 3, f3, l3, "G21", horizontal=False, h=7)

    # ------------------------------------------------------------ 8 Data quality
    ws = wb.create_sheet("Data quality")
    r = head(ws, "Data quality and checks",
             "how well the county files agree with each other and with the state map, and what still needs a person.",
             "shows what we can trust today and what is being fixed.")
    table(ws, r, ["County", "Parcels", "In both county files", "Only in parcel Excel", "With map shape", "% with map"],
          R["quality"], [12, 10, 16, 16, 14, 10])
    r += len(R["quality"]) + 3
    names = {"household": "Same address, different last name", "same_entity": "Same name, different address",
             "entity_link": "Person name inside a trust / LLC name", "c_o": "C/O used for many owners"}
    table(ws, r, ["Uncertain owner links (need a person)", "Links"],
          [(names.get(a, a), b) for a, b in R["review"]])
    r += len(R["review"]) + 3
    checks = [
        ("Section / township / range: tax roll vs parcel Excel", "100% match"),
        ("Owner name: tax roll vs parcel Excel", "94% Keith, 97% Arthur (rest likely recent changes)"),
        ("Loading the same file twice", "skipped automatically - no duplicates"),
        ("Tax amount field in the tax roll", "to be confirmed by the county"),
    ]
    table(ws, r, ["Check", "Result"], checks, [52, 50])

    # ------------------------------------------------------------ 9 How we can use it
    ws = wb.create_sheet("How we can use it")
    r = head(ws, "How this data can be used next", "ideas that the database already supports or is ready for.",
             "pick the ones that matter most and we prioritise them.")
    uses = [
        ("Call list", "Rank owner groups by acres in the target area and decision-maker score; one call per family instead of per name.", "Ready"),
        ("Close.com", "Each group becomes a Lead, each person a Contact; call outcomes come back into the database.", "Tables ready - sync to build"),
        ("Felt map", "Parcels coloured by status / owner group / acres; click a parcel to see owners and group.", "Map layer ready - publish to build"),
        ("Lease boundary", "Cut parcels and owners to the lease area; show % of each parcel inside it.", "Ready - needs the boundary file"),
        ("Section / township / range search", "List all parcels and owner groups in any T-R-S.", "Ready"),
        ("Skip tracing", f"Trace only the {with_dm:,} likely decision makers instead of all {owners:,} names; phones keep a Do Not Call flag.", "Tables ready - vendor to choose"),
        ("Title back-test", "Compare tax-roll owner with the mineral owner from title work, per parcel.", "Ready - needs title data"),
        ("Entity research", f"{groups - with_dm:,} groups are only trusts / companies: find the people behind them.", "List ready"),
        ("Absentee owners", f"{out_parcels:,} parcels ({out_acres:,.0f} acres) have all owners outside Nebraska - mail / phone campaign.", "Ready"),
        ("More counties", "Lincoln, Perkins and McPherson load with the same one command.", "Ready - needs files"),
    ]
    table(ws, r, ["Use", "What it gives you", "Status"], uses, [22, 90, 30])

    for s in wb.worksheets:
        s.sheet_properties.tabColor = BLUE
    wb.save(out)
    print("saved", out, wb.sheetnames)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "LandCo_Data_Insights.xlsx")
