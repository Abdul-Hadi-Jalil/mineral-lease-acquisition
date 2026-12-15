"""Excel report: parcels inside each prospect buy outline (by tier).

    cd db/loader
    uv run --no-project --python 3.12 --with "psycopg[binary]" --with openpyxl --with shapely python build_prospect_report.py "<output.xlsx>"

Re-run any time: new prospects (PROSPECT D, PROSPECT C) and owner names (once county records are loaded)
appear automatically. Sheets: "Summary" (per prospect / tier), "Parcels" (one row per parcel per prospect,
with the innermost tier it touches, the acres inside each tier and the parcel details) and "Largest parcels".

Owner columns appear only once owner names exist (county records loaded). Well counts / use come from the
state well registry files in data_check/wells_<County>.geojson (Nebraska DNR, see db/README.md); well owner
names are deliberately not shown.
"""
import json
import sys
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from shapely import STRtree
from shapely.geometry import Point, shape

import dbconn

WELLS_DIR = Path(__file__).resolve().parents[3] / "data_check"   # data lives outside the code folder

ROWS = """
SELECT a.prospect, a.tier, CASE m.county WHEN 'mcpherson' THEN 'McPherson' ELSE initcap(m.county) END AS county, m.parcel_id, m.plss_key, p.legal_description,
       round(m.acres, 1) AS parcel_acres,
       round((ST_Area(ST_Intersection(m.geom, a.geom)::geography) / 4046.8564224)::numeric, 1) AS acres_inside,
       p.total_value, p.last_sale_date, p.last_sale_amount, m.owners, m.group_label,
       p.in_tax_roll OR p.in_gis_export AS has_county_records,
       p.acres_deeded, p.property_class, nullif(trim(concat_ws(', ', p.situs_address, p.situs_city)), '') AS address,
       p.taxing_district, p.school_district, p.deed_book, p.deed_page, ST_AsGeoJSON(m.geom) AS geojson,
       ST_AsGeoJSON(ST_Intersection(m.geom, a.geom)) AS part_geojson
FROM gis.area_of_interest a
JOIN gis.v_parcel_map m ON ST_Intersects(m.geom, a.geom)
JOIN core.parcel p ON p.parcel_uid = m.parcel_uid
WHERE a.kind = 'prospect'
ORDER BY a.prospect, a.tier, m.county, m.parcel_id
"""
TIERS = "SELECT prospect, tier, acres FROM gis.area_of_interest WHERE kind = 'prospect' ORDER BY 1, 2"
# land the operator already holds (kind 'lease_boundary'): shown, marked "already leased" in yellow (client request)
LEASED = """
SELECT a.name, a.acres, CASE m.county WHEN 'mcpherson' THEN 'McPherson' ELSE initcap(m.county) END AS county, m.parcel_id, m.plss_key, p.legal_description,
       round(m.acres, 1) AS parcel_acres,
       round((ST_Area(ST_Intersection(m.geom, a.geom)::geography) / 4046.8564224)::numeric, 1) AS acres_inside,
       p.total_value, p.property_class, m.owners, p.in_tax_roll OR p.in_gis_export AS has_county_records
FROM gis.area_of_interest a
JOIN gis.v_parcel_map m ON ST_Intersects(m.geom, a.geom)
JOIN core.parcel p ON p.parcel_uid = m.parcel_uid
WHERE a.kind = 'lease_boundary'
ORDER BY a.name, m.county, m.parcel_id
"""
LEASE_AREAS = "SELECT name, acres FROM gis.area_of_interest WHERE kind = 'lease_boundary' ORDER BY 1"
MIN_ACRES = 0.5   # overlaps under this AND under EDGE_SHARE of the parcel are map-edge noise, left out entirely
                  # (a small town lot fully inside a tier is kept: it is under 0.5 ac but 100% inside)
# a parcel counts as inside a tier only with >= EDGE_ACRES or >= EDGE_SHARE of the parcel inside;
# smaller overlaps are "edge" parcels: listed, but not counted (they overstate how many owners to approach)
EDGE_ACRES = 10
EDGE_SHARE = 0.10

# Property_Parcel_Type codes per Nebraska assessor rules (Title 350, Ch. 10): only the codes we are sure of
PROPERTY_TYPE = {"01": "Residential", "03": "Commercial", "05": "Agricultural", "11": "Exempt"}
EXEMPT = "11"
TOP_N = 10          # "largest N parcels cover X% of the tier"
COVER_SHARE = 0.80  # "parcels needed to reach 80% of the tier's parcel acres"
LAND_USES = ["Ag - irrigation well in tier", "Ag - grazing / dryland", "Residential", "Commercial", "Exempt", "Other"]

HEAD = PatternFill("solid", fgColor="1F4E78")
TIER_FILL = {1: "C6EFCE", 2: "BDD7EE", 3: "F8CBAD"}   # green / light blue / orange - yellow is kept for "leased"
LEASED_FILL = PatternFill("solid", fgColor="FFFF00")    # standard "already leased" highlight
thin = Side(style="thin", color="BFBFBF")
BORDER = Border(left=thin, right=thin, top=thin, bottom=thin)


def header(ws, row, cols, widths):
    for c, (h, w) in enumerate(zip(cols, widths), 1):
        x = ws.cell(row, c, h)
        x.font = Font(bold=True, color="FFFFFF"); x.fill = HEAD; x.border = BORDER
        x.alignment = Alignment(wrap_text=True, vertical="center")
        ws.column_dimensions[get_column_letter(c)].width = w


def load_wells(counties):
    """Registered wells for the given counties: list of (point, properties)."""
    wells = []
    for c in sorted(counties):
        f = WELLS_DIR / f"wells_{c}.geojson"
        if not f.exists():
            print(f"  note: {f.name} not found, no well data for {c}")
            continue
        for feat in json.loads(f.read_text(encoding="utf-8"))["features"]:
            if feat.get("geometry"):
                wells.append((shape(feat["geometry"]), feat["properties"]))
    return wells


def well_info(geom, tree, wells):
    """Active well count, uses and permitted irrigated acres of wells inside one parcel."""
    inside = [wells[i][1] for i in tree.query(geom, predicate="contains")]
    active = [w for w in inside if (w.get("Status") or "").startswith("Active")]
    uses = Counter(w.get("WellUseDescription") or "Other" for w in active)
    irr = sum(w.get("Acres") or 0 for w in active if w.get("WellUseDescription") == "Irrigation")
    latest = max((w["RegistrationDate"] for w in active if w.get("RegistrationDate") is not None), default=None)
    latest = date(1970, 1, 1) + timedelta(milliseconds=latest) if latest is not None else None
    return dict(wells=len(active) or None,
                uses=", ".join(f"{u} {n}" for u, n in uses.most_common()) or None,
                irr=irr or None, well_date=latest)


def irrigation_wells(geom, tree, wells):
    """Active irrigation wells inside a geometry (e.g. the part of a parcel inside a tier)."""
    return [wells[i][1] for i in tree.query(geom, predicate="contains")
            if (wells[i][1].get("Status") or "").startswith("Active")
            and wells[i][1].get("WellUseDescription") == "Irrigation"]


def not_noise(ins, pac):
    return ins >= MIN_ACRES or (pac and ins >= EDGE_SHARE * float(pac))


def main(out):
    with dbconn.connect("landco_readonly") as conn:
        rows = [r for r in conn.execute(ROWS).fetchall() if not_noise(r[7], r[6])]
        tiers = conn.execute(TIERS).fetchall()
        lease_rows = conn.execute(LEASED).fetchall()
        lease_areas = conn.execute(LEASE_AREAS).fetchall()

    def counts_inside(ins, pac):
        return ins >= EDGE_ACRES or (pac and ins >= EDGE_SHARE * float(pac))

    # parcels on land the operator already holds (same inside rule as the tiers)
    leased_parcels = [r for r in lease_rows if not_noise(r[7], r[6]) and counts_inside(r[7], r[6])]
    leased = {(r[2], r[3]): r for r in leased_parcels}

    # one row per (prospect, parcel): innermost tier + acres inside each tier
    parcels = {}
    for (pr, tier, county, pid, plss, legal, pac, ins, val, sdate, samt, owners, group, has_rec,
         deeded, pclass, addr, taxd, school, book, page, gj, part_gj) in rows:
        k = (pr, county, pid)
        deed = " / ".join(x for x in (f"Book {book}" if book else None, f"Page {page}" if page else None) if x)
        d = parcels.setdefault(k, dict(prospect=pr, county=county, pid=pid, plss=plss, legal=legal, acres=pac,
                                       value=val, sdate=sdate, samt=samt, owners=owners, group=group,
                                       has_rec=has_rec, deeded=deeded, pclass=pclass, addr=addr, taxd=taxd,
                                       school=school, deed=deed or None, deed_key=(county, book, page) if book and page else None,
                                       geojson=gj, inside={}, counted=set(), parts={}))
        d["inside"][tier] = ins
        d["parts"][tier] = part_gj
        if counts_inside(ins, pac):
            d["counted"].add(tier)
    for d in parcels.values():
        d["best"] = min(d["counted"], default=None)   # None = only an edge contact with every tier
        d["edge"] = sorted(set(d["inside"]) - d["counted"])
        lr = leased.get((d["county"], d["pid"]))
        d["leased"] = f"Yes - {float(lr[7]):,.0f} ac in {lr[0]}" if lr else None

    # parcels in this report recorded on the same deed (same book/page): often one owner
    same_deed = defaultdict(set)
    for d in parcels.values():
        if d["deed_key"]:
            same_deed[d["deed_key"]].add(d["pid"])
    for d in parcels.values():
        n = len(same_deed.get(d["deed_key"], ()))
        d["same_deed"] = n if n > 1 else None

    # registered wells inside each parcel (state well registry)
    wells = load_wells({p["county"] for p in parcels.values()})
    tree = STRtree([w[0] for w in wells]) if wells else None
    geoms = {}
    for p in parcels.values():
        key = (p["county"], p["pid"])
        if key not in geoms:
            geoms[key] = well_info(shape(json.loads(p["geojson"])), tree, wells) if tree else {}
        p.update(geoms[key] or dict(wells=None, uses=None, irr=None, well_date=None))
        # irrigation wells inside the part of the parcel that lies in each tier
        p["tier_irr"] = {t: irrigation_wells(shape(json.loads(g)), tree, wells) if tree else []
                         for t, g in p["parts"].items()}
    show_owners = any(p["owners"] for p in parcels.values())
    for p in parcels.values():
        p["ptype"] = PROPERTY_TYPE.get(p["pclass"] or "", f"Code {p['pclass']}" if p["pclass"] else None)
        if p["pclass"] == "05":
            p["use"] = "Ag - has irrigation well" if "Irrigation" in (p["uses"] or "") else "Ag - grazing / dryland"
        else:
            p["use"] = {"01": "Residential", "03": "Commercial", EXEMPT: "Exempt"}.get(p["pclass"], "Other")
        p["per_acre"] = round(float(p["value"]) / float(p["acres"])) if p["value"] and p["acres"] else None
    max_tier = max((t for _, t, _ in tiers), default=1)

    wb = Workbook()
    ws = wb.active; ws.title = "Summary"
    ws["A1"] = "Parcels inside the prospect buy outlines"; ws["A1"].font = Font(bold=True, size=14)
    ws["A2"] = ("Parcel shapes and details: Nebraska statewide parcel layer. Prospect outlines: operator shapefiles. "
                "Tiers are nested (Tier 2 includes Tier 1, Tier 3 includes Tiers 1 and 2). "
                "Owner names come from county records (Keith and Arthur loaded; other counties when their "
                "records arrive). Yellow = already leased.")
    ws["A2"].font = Font(italic=True, color="555555")
    cols = ["Prospect", "Tier", "Tier acres", "Parcels inside", "Parcel acres inside", "New parcels in this tier",
            f"Edge parcels, not counted (under {EDGE_ACRES} ac and {EDGE_SHARE:.0%} inside)",
            "By county", "Townships (T-R)", f"Largest {TOP_N} parcels cover (% of acres inside)",
            f"Parcels needed for {COVER_SHARE:.0%} of acres", "Parcels of 160+ acres inside",
            "Est. assessed value inside tier", "Avg assessed value per acre", "Exempt parcels (acres inside)",
            "Land use (acres inside)", "Active irrigation wells inside tier", "Irrigated acres on their well permits",
            "Already leased parcels (acres inside)"]
    cols += ["Parcels with owner names"] if show_owners else []
    header(ws, 4, cols, [12, 6, 11, 10, 12, 12, 16, 24, 30, 13, 12, 11, 15, 12, 14, 34, 12, 13, 14, 13])
    r = 5
    for pr, tier, tacres in tiers:
        sel = [p for p in parcels.values() if p["prospect"] == pr and tier in p["counted"]]
        edge = [p for p in parcels.values() if p["prospect"] == pr and tier in p["edge"]]
        by_c = defaultdict(int)
        for p in sel: by_c[p["county"]] += 1
        twp = sorted({p["plss"][:9] for p in sel if p["plss"]})
        vals = [pr, tier, round(tacres or 0), len(sel), round(sum(p["inside"][tier] for p in sel)),
                sum(1 for p in sel if p["best"] == tier),
                f"{len(edge)} ({sum(float(p['inside'][tier]) for p in edge):,.0f} ac)",
                ", ".join(f"{c} {n}" for c, n in sorted(by_c.items())),
                ", ".join(t.replace("T0", "T").replace("N-R", "N R") for t in twp)]
        ins = sorted((float(p["inside"][tier]) for p in sel), reverse=True)
        total = sum(ins) or 1
        need, acc = 0, 0.0
        for a in ins:
            if acc >= COVER_SHARE * total: break
            acc += a; need += 1
        est = sum(float(p["value"]) * min(1.0, float(p["inside"][tier]) / float(p["acres"]))
                  for p in sel if p["value"] and p["acres"])
        val_acres = sum(float(p["inside"][tier]) for p in sel if p["value"] and p["acres"])
        ex = [p for p in sel if p["pclass"] == EXEMPT]
        irr_wells = {w.get("GlobalID") or w.get("RegistrationNumber"): w for p in sel for w in p["tier_irr"][tier]}
        uses = defaultdict(float)
        for p in sel:
            u = p["use"]
            if p["pclass"] == "05":
                u = "Ag - irrigation well in tier" if p["tier_irr"][tier] else "Ag - grazing / dryland"
            uses[u] += float(p["inside"][tier])
        vals += [f"{sum(ins[:TOP_N]) / total:.0%}", need, sum(1 for a in ins if a >= 160), round(est),
                 round(est / val_acres) if val_acres else None,
                 f"{len(ex)} ({sum(float(p['inside'][tier]) for p in ex):,.0f} ac)",
                 "\n".join(f"{u}: {uses[u]:,.0f} ac ({uses[u] / total:.0%})" for u in LAND_USES if uses.get(u)),
                 len(irr_wells), round(sum(w.get("Acres") or 0 for w in irr_wells.values()))]
        lsel = [p for p in sel if p["leased"]]
        vals.append(f"{len(lsel)} ({sum(float(p['inside'][tier]) for p in lsel):,.0f} ac)")
        if show_owners:
            vals.append(f"{sum(1 for p in sel if p['owners'])} of {len(sel)}")
        for c, v in enumerate(vals, 1):
            x = ws.cell(r, c, v); x.border = BORDER; x.alignment = Alignment(wrap_text=True, vertical="top")
        ws.cell(r, 2).fill = PatternFill("solid", fgColor=TIER_FILL.get(tier, "FFFFFF"))
        r += 1
    for c, fmt in ((3, "#,##0"), (4, "#,##0"), (5, "#,##0"), (6, "#,##0"), (13, "$#,##0"), (14, "$#,##0"),
                   (17, "#,##0"), (18, "#,##0")):
        for row in ws.iter_rows(min_row=5, max_row=r - 1, min_col=c, max_col=c):
            row[0].number_format = fmt

    # already-leased land (the operator holds it): own block, yellow
    if lease_areas:
        r += 1
        ws.cell(r, 1, "Already leased land (operator)").font = Font(bold=True, size=12)
        r += 1
        header(ws, r, ["Area", "", "Area acres", "Parcels inside", "Parcel acres inside", "", "", "By county",
                       "Townships (T-R)"], [12, 6, 11, 10, 12, 12, 16, 24, 30])
        r += 1
        for name, aacres in lease_areas:
            sel = [x for x in leased_parcels if x[0] == name]
            by_c = defaultdict(int)
            for x in sel: by_c[x[2]] += 1
            twp = sorted({x[4][:9] for x in sel if x[4]})
            vals = [name, None, round(aacres or 0), len(sel), round(sum(float(x[7]) for x in sel)), None, None,
                    ", ".join(f"{c} {n}" for c, n in sorted(by_c.items())),
                    ", ".join(t.replace("T0", "T").replace("N-R", "N R") for t in twp)]
            for c, v in enumerate(vals, 1):
                x = ws.cell(r, c, v); x.border = BORDER; x.fill = LEASED_FILL
                x.alignment = Alignment(wrap_text=True, vertical="top")
            for c in (3, 4, 5):
                ws.cell(r, c).number_format = "#,##0"
            r += 1

    ws2 = wb.create_sheet("Parcels")
    # (header, width, value, number format)
    spec = ([("Prospect", 11, lambda p: p["prospect"], None),
             ("Innermost tier", 9, lambda p: p["best"] if p["best"] else "Edge only", None),
             ("Edge of tier (not counted)", 10, lambda p: ", ".join(str(t) for t in p["edge"]) or None, None),
             ("Already leased", 16, lambda p: p["leased"], "wrap"),
             ("County", 11, lambda p: p["county"], None), ("Parcel ID", 13, lambda p: p["pid"], None),
             ("Section-Township-Range", 17, lambda p: p["plss"], None),
             ("Legal description", 40, lambda p: p["legal"], "wrap"), ("Parcel acres", 9, lambda p: p["acres"], None)]
            + [(f"Acres inside Tier {t}", 10, lambda p, t=t: p["inside"].get(t), None) for t in range(1, max_tier + 1)]
            + [("Deeded acres", 9, lambda p: p["deeded"], None),
               ("Land use", 14, lambda p: p["use"], None),
               ("Assessed value", 12, lambda p: p["value"], "$#,##0"),
               ("Assessed value per acre", 11, lambda p: p["per_acre"], "$#,##0"),
               ("Last sale date", 11, lambda p: p["sdate"], "mm/dd/yyyy"),
               ("Last sale price", 12, lambda p: p["samt"], "$#,##0")]
            + ([("Owner (county records)", 34,
                 lambda p: p["owners"] or ("(not matched)" if p["has_rec"] else "(pending county records)"), "wrap"),
                ("Owner group", 24, lambda p: p["group"], None)] if show_owners else [])
            + [("Active wells (whole parcel)", 9, lambda p: p["wells"], None), ("Well use", 22, lambda p: p["uses"], None),
               ("Irrigated acres (well permits)", 12, lambda p: p["irr"], None),
               ("Latest well registration", 12, lambda p: p["well_date"], "mm/dd/yyyy"),
               ("Property type", 12, lambda p: p["ptype"], None),
               ("Property address", 24, lambda p: p["addr"], None), ("Tax district", 12, lambda p: p["taxd"], None),
               ("School district", 26, lambda p: p["school"], None), ("Deed reference", 18, lambda p: p["deed"], None),
               ("Parcels in this report on the same deed", 12, lambda p: p["same_deed"], None)])
    cols = [c[0] for c in spec]
    header(ws2, 1, cols, [c[1] for c in spec])
    ordered = sorted(parcels.values(),
                     key=lambda p: (p["prospect"], p["best"] or 99, p["county"], p["plss"] or "", p["pid"]))
    for i, p in enumerate(ordered, 2):
        for c, (_, _, get, fmt) in enumerate(spec, 1):
            v = get(p)
            x = ws2.cell(i, c, float(v) if hasattr(v, "as_integer_ratio") and not isinstance(v, (int, float)) else v)
            x.border = BORDER; x.alignment = Alignment(vertical="top", wrap_text=(fmt == "wrap"))
            if fmt and fmt != "wrap":
                x.number_format = fmt
            if p["leased"]:
                x.fill = LEASED_FILL
        if not p["leased"]:
            ws2.cell(i, 2).fill = PatternFill("solid", fgColor=TIER_FILL.get(p["best"], "D9D9D9"))
    ws2.freeze_panes = "E2"
    ws2.auto_filter.ref = f"A1:{get_column_letter(len(cols))}{len(ordered) + 1}"

    # largest parcels per prospect / tier: how few deals cover most of the land
    ws4 = wb.create_sheet("Largest parcels", 1)
    header(ws4, 1, ["Prospect", "Tier", "Rank", "County", "Parcel ID", "Section-Township-Range", "Acres inside tier",
                    "Share of tier acres", "Cumulative share", "Land use", "Assessed value"],
           [11, 6, 6, 11, 13, 17, 11, 10, 11, 20, 13])
    r = 2
    for pr, tier, _ in tiers:
        sel = sorted((p for p in parcels.values() if p["prospect"] == pr and tier in p["counted"]),
                     key=lambda p: p["inside"][tier], reverse=True)
        total = sum(float(p["inside"][tier]) for p in sel) or 1
        cum = 0.0
        for rank, p in enumerate(sel[:TOP_N], 1):
            a = float(p["inside"][tier]); cum += a
            vals = [pr, tier, rank, p["county"], p["pid"], p["plss"], a, a / total, cum / total, p["use"],
                    float(p["value"]) if p["value"] else None]
            for c, v in enumerate(vals, 1):
                x = ws4.cell(r, c, v); x.border = BORDER
            ws4.cell(r, 2).fill = PatternFill("solid", fgColor=TIER_FILL.get(tier, "FFFFFF"))
            ws4.cell(r, 7).number_format = "#,##0.0"; ws4.cell(r, 8).number_format = "0%"
            ws4.cell(r, 9).number_format = "0%"; ws4.cell(r, 11).number_format = "$#,##0"
            r += 1
    ws4.freeze_panes = "A2"

    # parcels on already-leased land
    if lease_areas:
        ws5 = wb.create_sheet("Already leased")
        lcols = ["Leased area", "County", "Parcel ID", "Section-Township-Range", "Legal description", "Parcel acres",
                 "Acres inside leased area", "Assessed value", "Property type"]
        lwid = [30, 11, 13, 17, 40, 9, 11, 12, 12]
        if show_owners:
            lcols.append("Owner (county records)"); lwid.append(34)
        header(ws5, 1, lcols, lwid)
        for i, x in enumerate(leased_parcels, 2):
            name, _, county, pid, plss, legal, pac, ins, val, pclass, owners, has_rec = x
            vals = [name, county, pid, plss, legal, float(pac) if pac is not None else None, float(ins),
                    float(val) if val else None,
                    PROPERTY_TYPE.get(pclass or "", f"Code {pclass}" if pclass else None)]
            if show_owners:
                vals.append(owners or ("(not matched)" if has_rec else "(pending county records)"))
            for c, v in enumerate(vals, 1):
                cell = ws5.cell(i, c, v); cell.border = BORDER; cell.fill = LEASED_FILL
                cell.alignment = Alignment(vertical="top", wrap_text=(c in (5, 10)))
            ws5.cell(i, 8).number_format = "$#,##0"
        ws5.freeze_panes = "D2"

    wb.save(out)
    print(f"saved {out}: {len(tiers)} tiers, {len(ordered)} parcel rows, {len(wells)} wells checked, "
          f"owner columns {'shown' if show_owners else 'hidden (no owner names yet)'}, "
          f"leased areas {len(lease_areas)} with {len(leased_parcels)} parcels, "
          f"prospect rows marked leased {sum(1 for p in ordered if p['leased'])}")
    for pr, tier, _ in tiers:
        print(" ", pr, tier, "counted", sum(1 for p in parcels.values() if p["prospect"] == pr and tier in p["counted"]),
              "edge", sum(1 for p in parcels.values() if p["prospect"] == pr and tier in p["edge"]))


if __name__ == "__main__":
    main(sys.argv[1])
