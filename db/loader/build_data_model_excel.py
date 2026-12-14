"""Build client-facing Excel files that explain the database: one file per schema,
one sheet per table/view, real columns / keys / row counts from the database, and
ILLUSTRATIVE sample rows (made-up names) that follow one example family through
every layer. No real owner data is written.

usage: python build_data_model_excel.py <output folder>
"""
import pathlib
import sys

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

import dbconn
import taxroll_layout as TL

SCHEMAS = ["meta", "raw", "staging", "core", "match", "crm", "gis"]
SCHEMA_TITLE = {
    "meta": "1 - meta: load log (which file was loaded, when)",
    "raw": "2 - raw: county files exactly as received",
    "staging": "3 - staging: files split into columns",
    "core": "4 - core: clean parcels, owners, links, groups",
    "match": "5 - match: how owners are linked (entity resolution)",
    "crm": "6 - crm: Close.com IDs and call outcomes",
    "gis": "7 - gis: maps, lease boundary, section/township/range",
}
DESC = {
    "meta.county": "The five counties.",
    "meta.load_batch": "One row per file loaded. The fingerprint (file_sha256) stops the same file from being loaded twice.",
    "raw.keith_tax_roll": "Tax-roll .txt file, one row per line, untouched (506 characters). One table per county.",
    "raw.keith_gis_parcel": "Parcel Excel file, one row per Excel row, every column kept as-is. One table per county.",
    "raw.keith_district": "Tax district levy Excel file, untouched. One table per county.",
    "raw.keith_parcel_shape": "Parcel map shapes from the Nebraska state parcel layer, untouched. One table per county.",
    "staging.tax_roll": "Each tax-roll line cut into fields (name, address, legal, section/township/range, tax).",
    "staging.gis_parcel": "Each parcel Excel row in typed columns.",
    "staging.district_levy": "Tax district levies in typed columns.",
    "staging.parcel_shape": "Map shapes converted to PostGIS geometry.",
    "core.parcel": "One row per parcel: Excel + tax roll + map shape merged. Unique per county + parcel ID.",
    "core.parcel_building": "Buildings on a parcel (the Excel repeats a parcel once per building).",
    "core.owner": "One row per owner name at a mailing address. Person vs trust / LLC / company / government.",
    "core.parcel_owner": "WHO OWNS WHAT: links a parcel to an owner, with the role (owner, co-owner, trustee, c/o).",
    "core.owner_group": "A family / household / person + their trust or LLC. Becomes one Lead in Close.",
    "core.owner_group_member": "Which owner is in which group.",
    "core.skip_trace_result": "Skip-trace answers per owner (vendor, date, age). Filled later.",
    "core.phone": "Phone numbers per owner, with type, rank and Do Not Call flag. Filled later.",
    "core.email": "Emails per owner. Filled later.",
    "core.relative": "Relatives / associates per owner (1st / 2nd degree). Filled later.",
    "core.title_finding": "Title work per parcel: instrument, date, mineral reservation yes/no, source doc. Filled later.",
    "core.v_parcel_owner_summary": "VIEW: one line per parcel with its owners, c/o and group.",
    "core.v_group": "VIEW: groups with members and decision maker.",
    "core.v_backtest_tax_vs_title": "VIEW: tax-roll owner vs title (mineral) owner, result match / partial / no match.",
    "match.run": "One row per matching run, with its settings and results.",
    "match.candidate": "Every link found between two owners: type, score, reasons, rule, status.",
    "match.override": "Manual decisions (merge / split). Always win over the computer.",
    "match.v_review": "VIEW: links the computer was not sure about, for a person to check.",
    "crm.close_lead": "Group <-> Close Lead ID. Filled when Close sync is built.",
    "crm.close_contact": "Owner <-> Close Contact ID. Filled when Close sync is built.",
    "crm.call_outcome": "Call results written back from Close.",
    "crm.sync_log": "Each Close sync run.",
    "gis.area_of_interest": "Lease boundary / area of interest shapes (waiting for the file).",
    "gis.plss_section": "Section / township / range shapes.",
    "gis.v_parcel_map": "VIEW: map layer for Felt (parcel shape, owner, group, status).",
    "gis.v_parcel_in_aoi": "VIEW: parcels inside the lease boundary.",
}

# ------------------------------------------------------------------ illustrative example
GEOM = "MULTIPOLYGON(((-101.712 41.131, -101.703 41.131, -101.703 41.124, -101.712 41.124, -101.712 41.131)))"
GEOM2 = "MULTIPOLYGON(((-101.703 41.131, -101.685 41.131, -101.685 41.124, -101.703 41.124, -101.703 41.131)))"


def fake_line(**v):
    line = [" "] * TL.LINE_LENGTH
    for k, val in v.items():
        a, b = TL.FIELDS[k]
        s = str(val)
        s = s.rjust(b - a, "0") if s.isdigit() else s.ljust(b - a)
        line[a:b] = s[: b - a]
    return "".join(line)


LINE1 = fake_line(tax_year="2026", statement_no="000777", parcel_id="000123456", other_id="000100300",
                  owner_name_1="DOE, JOHN A & MARY B", owner_name_2="C/O ROBERT SMITH",
                  mail_addr_1="PO BOX 12", mail_city_state_zip="PLAINVIEW, NE 69153",
                  legal_description="SW1/4 6-13-38 160.00 AC", plss_prefix="00", section="06",
                  township="013", range="38", code_413="0000", tax_amount_cents="000215618",
                  flag_426="N", amount_435_cents="000215618", flag_444="N")
LINE2 = fake_line(tax_year="2026", statement_no="000778", parcel_id="000123789", other_id="000100400",
                  owner_name_1="DOE FAMILY TRUST", owner_name_2="DOE, JANE B TRUSTEE",
                  mail_addr_1="PO BOX 12", mail_city_state_zip="PLAINVIEW, NE 69153",
                  legal_description="N1/2 7-13-38 320.00 AC", plss_prefix="00", section="07",
                  township="013", range="38", code_413="0000", tax_amount_cents="000348920",
                  flag_426="N", amount_435_cents="000348920", flag_444="N")

P1 = dict(parcel_uid=5001, county_fips="101", parcel_id="000123456", state_pid="101-000123456",
          geo_location="3071-06-0-00000-000-0001", legal_description="SW1/4 6-13-38 160.00 AC", section=6,
          township=13, range=38, range_dir="W", plss_key="T013N-R38W-S06", acres_deeded=160, acres_gis=159.6,
          irrigation_type="Pivot", property_class="2010", total_value=412500, taxing_district="1",
          school_district="Plainview Public Schools", tax_year=2026, tax_amount=2156.18, deed_book="210",
          deed_page="455", last_sale_date="2015-04-02", last_sale_amount=0, in_tax_roll=True,
          in_gis_export=True, status="new", geom=GEOM, first_batch_id=6, last_batch_id=7)
P2 = dict(P1, parcel_uid=5002, parcel_id="000123789", state_pid="101-000123789",
          legal_description="N1/2 7-13-38 320.00 AC", section=7, plss_key="T013N-R38W-S07", acres_deeded=320,
          acres_gis=318.9, total_value=667200, tax_amount=3489.20, geom=GEOM2)
ADDR = dict(mail_addr_1="PO BOX 12", mail_addr_2=None, mail_city="PLAINVIEW", mail_state="NE",
            mail_zip5="69153", address_key="PO BOX 12 | 69153")
O = {
    101: dict(owner_id=101, owner_type="person", name_raw="DOE, JOHN A & MARY B", name_norm="DOE JOHN A",
              first_name="JOHN", middle_name="A", last_name="DOE", canonical_owner_id=101, **ADDR),
    102: dict(owner_id=102, owner_type="person", name_raw="DOE, JOHN A & MARY B", name_norm="DOE MARY B",
              first_name="MARY", middle_name="B", last_name="DOE", canonical_owner_id=102, **ADDR),
    103: dict(owner_id=103, owner_type="trust", name_raw="DOE FAMILY TRUST", name_norm="DOE FAMILY TRUST",
              entity_name="DOE", canonical_owner_id=103, **ADDR),
    104: dict(owner_id=104, owner_type="person", name_raw="DOE, JANE B TRUSTEE", name_norm="DOE JANE B",
              first_name="JANE", middle_name="B", last_name="DOE", canonical_owner_id=104, **ADDR),
    105: dict(owner_id=105, owner_type="person", name_raw="ROBERT SMITH", name_norm="SMITH ROBERT",
              first_name="ROBERT", last_name="SMITH", canonical_owner_id=105, **ADDR),
    107: dict(owner_id=107, owner_type="person", name_raw="DOE, MARY B", name_norm="DOE MARY B",
              first_name="MARY", middle_name="B", last_name="DOE", canonical_owner_id=107, mail_addr_1="123 ELM ST",
              mail_city="DENVER", mail_state="CO", mail_zip5="80202", address_key="123 ELM ST | 80202"),
}
SIGNALS = ('{"version": "v1", "is_person": true, "trustee": false, "owner_or_co_owner": true, "care_of": false, '
           '"share_of_group_acres": 0.333, "nebraska_address": true, "named_first_on_parcel": true}')
MEMBERS = "DOE JOHN A / DOE MARY B / DOE FAMILY TRUST / DOE JANE B / SMITH ROBERT"
REC1 = '{"Parcel Identification": "000123456", "Title/Deed Name 1": "DOE, JOHN A & MARY B", "Legal Section": "06", "Legal Township": "13", "Legal Range": "38", "Legal Acres": 160, ...}'


def cand(i, a, b, lt, score, reasons, method, status="auto_accepted"):
    return dict(candidate_id=i, owner_a=a, owner_b=b, link_type=lt, score=score, reasons=reasons,
                method=method, status=status, run_id=3)


SAMPLES = {
    "meta.county": [dict(county_fips="101", name="keith", state="NE"), dict(county_fips="005", name="arthur", state="NE")],
    "meta.load_batch": [
        dict(batch_id=6, county_fips="101", source_kind="gis_parcel", file_name="keith_GISExport_Parcel_261207010159.xlsx",
             file_sha256="9f2c...e41a", file_bytes=3465961, row_count=10845, status="parsed", loaded_at="2026-12-08 14:20"),
        dict(batch_id=7, county_fips="101", source_kind="tax_roll", file_name="Keith_RealTaxesExport_261207034806_261204.txt",
             file_sha256="51ab...07cd", file_bytes=4892548, row_count=9631, status="parsed", loaded_at="2026-12-08 14:21"),
        dict(batch_id=8, county_fips="101", source_kind="parcel_shape", file_name="parcels_Keith_101.geojson",
             file_sha256="c3d9...88f0", row_count=9408, status="parsed", loaded_at="2026-12-08 14:22")],
    "raw.keith_tax_roll": [dict(batch_id=7, line_no=1, line=LINE1), dict(batch_id=7, line_no=2, line=LINE2)],
    "raw.keith_gis_parcel": [dict(batch_id=6, row_no=1, record=REC1)],
    "raw.keith_district": [dict(batch_id=4, row_no=1, record='{"Tax Year": 2026, "District": "1", "District Levy": 1.335238, "Fund": "...", ...}')],
    "raw.keith_parcel_shape": [dict(batch_id=8, row_no=1, feature='{"type": "Feature", "properties": {"Parcel_ID": "000123456", "GIS_Acres": 159.6, ...}, "geometry": {...}}')],
    "staging.tax_roll": [
        dict(batch_id=7, line_no=1, county_fips="101", tax_year=2026, statement_no="000777", parcel_id="000123456",
             other_id="000100300", owner_name_1="DOE, JOHN A & MARY B", owner_name_2="C/O ROBERT SMITH",
             mail_addr_1="PO BOX 12", mail_city_state_zip="PLAINVIEW, NE 69153", mail_city="PLAINVIEW", mail_state="NE",
             mail_zip="69153", legal_description="SW1/4 6-13-38 160.00 AC", section=6, township=13, range=38,
             tax_amount=2156.18, extra='{"legal_str": {"section": 6, "township": 13, "range": 38}, "legal_acres": 160.0, ...}'),
        dict(batch_id=7, line_no=2, county_fips="101", tax_year=2026, statement_no="000778", parcel_id="000123789",
             owner_name_1="DOE FAMILY TRUST", owner_name_2="DOE, JANE B TRUSTEE", mail_addr_1="PO BOX 12",
             mail_city="PLAINVIEW", mail_state="NE", mail_zip="69153", legal_description="N1/2 7-13-38 320.00 AC",
             section=7, township=13, range=38, tax_amount=3489.20)],
    "staging.gis_parcel": [dict(batch_id=6, row_no=1, county_fips="101", parcel_id="000123456",
                                owner_name_1="DOE, JOHN A & MARY B", owner_name_2="C/O ROBERT SMITH", mail_addr_1="PO BOX 12",
                                mail_city="PLAINVIEW", mail_state="NE", mail_zip="69153",
                                legal_description="SW1/4 6-13-38 160.00 AC", section=6, township=13, range=38,
                                range_dir="W", acres=160, irrigation_type="Pivot", total_value=412500,
                                taxing_district="1", record="{...all Excel columns...}")],
    "staging.district_levy": [dict(batch_id=4, row_no=1, county_fips="101", tax_year=2026, district="1",
                                   district_description="1", district_levy=1.335238, fund="...", fund_levy=0.2510)],
    "staging.parcel_shape": [dict(batch_id=8, row_no=1, county_fips="101", parcel_id="000123456",
                                  state_pid="101-000123456", acres_gis=159.6, geom=GEOM)],
    "core.parcel": [P1, P2],
    "core.parcel_building": [dict(parcel_uid=5001, appraisal_id="9211", year_built=1978, floor_area=1680,
                                  building_cost_new=210000, style_1="Ranch", condition="Average", quality="Fair")],
    "core.owner": [O[k] for k in (101, 102, 103, 104, 105, 107)],
    "core.parcel_owner": [
        dict(parcel_uid=5001, owner_id=101, capacity="co_owner", source="tax_roll", name_position=1, active=True, first_batch_id=7, last_batch_id=7),
        dict(parcel_uid=5001, owner_id=102, capacity="co_owner", source="tax_roll", name_position=1, active=True, first_batch_id=7, last_batch_id=7),
        dict(parcel_uid=5001, owner_id=105, capacity="c_o", source="tax_roll", name_position=3, active=True, first_batch_id=7, last_batch_id=7),
        dict(parcel_uid=5002, owner_id=103, capacity="owner", source="tax_roll", name_position=1, active=True, first_batch_id=7, last_batch_id=7),
        dict(parcel_uid=5002, owner_id=104, capacity="trustee", source="tax_roll", name_position=2, active=True, first_batch_id=7, last_batch_id=7)],
    "core.owner_group": [
        dict(group_id=101, label="JOHN DOE", owner_count=5, parcel_count=2, total_acres=480,
             decision_maker_owner_id=101, decision_maker_score=0.733, score_signals=SIGNALS),
        dict(group_id=107, label="MARY DOE", owner_count=1, parcel_count=1, total_acres=80,
             decision_maker_owner_id=107, decision_maker_score=0.65)],
    "core.owner_group_member": [dict(owner_id=101, group_id=101, role="co_owner"), dict(owner_id=102, group_id=101, role="co_owner"),
                                dict(owner_id=103, group_id=101, role="owner"), dict(owner_id=104, group_id=101, role="trustee"),
                                dict(owner_id=105, group_id=101, role="c_o"), dict(owner_id=107, group_id=107, role="owner")],
    "core.skip_trace_result": [dict(result_id=1, owner_id=101, vendor="(vendor)", traced_at="(later)", hit=True, age=67, cost=0.02)],
    "core.phone": [dict(phone_id=1, owner_id=101, phone_e164="+13085550100", phone_type="mobile", rank=1,
                        vendor="(vendor)", result_id=1, do_not_call=False, dnc_checked_at="(later)")],
    "core.email": [dict(email_id=1, owner_id=101, email="john.doe@example.com", vendor="(vendor)", result_id=1)],
    "core.relative": [dict(relative_id=1, owner_id=101, related_name="DOE JANE B", relationship="sister",
                           degree="1st", related_owner_id=104, vendor="(vendor)", result_id=1)],
    "core.title_finding": [dict(finding_id=1, parcel_uid=5001, owner_id=101, instrument_no="2015-0455",
                                instrument_type="Warranty deed", recorded_date="2015-04-02", book="210", page="455",
                                grantor="ROE, PAUL", grantee="DOE, JOHN A & MARY B", mineral_reservation=True,
                                reservation_pct=0.5, mineral_owner_name="ROE PAUL", source_doc="(scan link)")],
    "core.v_parcel_owner_summary": [dict(parcel_uid=5001, owners="DOE JOHN A / DOE MARY B", care_of="SMITH ROBERT", group_id=101),
                                    dict(parcel_uid=5002, owners="DOE FAMILY TRUST / DOE JANE B", group_id=101)],
    "core.v_group": [dict(group_id=101, label="JOHN DOE", owner_count=5, parcel_count=2, total_acres=480,
                          decision_maker="DOE JOHN A", decision_maker_score=0.733, members=MEMBERS)],
    "core.v_backtest_tax_vs_title": [dict(finding_id=1, county_fips="101", parcel_id="000123456", instrument_no="2015-0455",
                                          mineral_reservation=True, mineral_owner_name="ROE PAUL",
                                          tax_roll_owners="DOE JOHN A / DOE MARY B", best_similarity=0.11, result="no match")],
    "match.run": [dict(run_id=3, started_at="2026-12-08 14:40", finished_at="2026-12-08 14:41",
                       params='{"auto": 0.85, "busy_address": 12, "busy_co": 5}', stats='{"auto_accepted": 11079, "needs_review": 2140, ...}')],
    "match.candidate": [
        cand(1, 101, 102, "co_owner", 0.95, "{named on the same parcel, co_owner + co_owner}", "R4_same_parcel"),
        cand(2, 101, 102, "household", 0.90, "{same mailing address, same last name}", "R3_household"),
        cand(3, 101, 103, "entity_link", 0.90, "{entity name has last name, same mailing address}", "R6_entity_name"),
        cand(4, 103, 104, "co_owner", 0.95, "{named on the same parcel, owner + trustee}", "R4_same_parcel"),
        cand(5, 101, 105, "c_o", 0.90, "{c/o on the same parcel}", "R5_care_of"),
        cand(6, 102, 107, "same_entity", 0.70, "{identical name, different state}", "R2_same_name_other_address", "needs_review")],
    "match.override": [dict(override_id=1, owner_a=102, owner_b=107, action="merge", link_type="same_entity",
                            note="(example) confirmed by phone: same Mary Doe, moved to Denver", created_by="analyst")],
    "match.v_review": [dict(candidate_id=6, link_type="same_entity", score=0.70, reasons="{identical name, different state}",
                            method="R2_same_name_other_address", owner_a=102, name_a="DOE MARY B", address_a="PO BOX 12 | 69153",
                            owner_b=107, name_b="DOE MARY B", address_b="123 ELM ST | 80202")],
    "crm.close_lead": [dict(group_id=101, close_lead_id="lead_(from Close)", synced_at="(later)")],
    "crm.close_contact": [dict(owner_id=101, close_contact_id="cont_(from Close)", close_lead_id="lead_(from Close)", synced_at="(later)")],
    "crm.call_outcome": [dict(outcome_id=1, close_activity_id="acti_(from Close)", owner_id=101, group_id=101,
                              phone_e164="+13085550100", outcome="Interested - call back", called_at="(later)")],
    "crm.sync_log": [dict(sync_id=1, direction="to_close", created=5360, updated=0, errors=0)],
    "gis.area_of_interest": [dict(aoi_id=1, name="(lease boundary from the client)", kind="lease_boundary", geom="MULTIPOLYGON(...)", source="(file)")],
    "gis.plss_section": [dict(township=13, range=38, range_dir="W", section=6, geom="MULTIPOLYGON(...)")],
    "gis.v_parcel_map": [dict(parcel_uid=5001, county="keith", parcel_id="000123456", plss_key="T013N-R38W-S06", section=6,
                              township=13, range=38, acres=160, status="new", owners="DOE JOHN A / DOE MARY B",
                              care_of="SMITH ROBERT", group_id=101, group_label="JOHN DOE", group_owners=5, group_parcels=2, geom=GEOM)],
    "gis.v_parcel_in_aoi": [dict(aoi_id=1, aoi_name="(lease boundary)", kind="lease_boundary", parcel_uid=5001,
                                 parcel_id="000123456", owners="DOE JOHN A / DOE MARY B", group_id=101, share_inside=1.0)],
}

STORY = [
    ("1", "The county sends files", "meta.load_batch", "Each file gets a batch_id and a fingerprint. Same file again = skipped."),
    ("2", "Kept exactly as received", "raw.keith_tax_roll", "Line 1: 'DOE, JOHN A & MARY B' ... 'C/O ROBERT SMITH' ... parcel 000123456."),
    ("3", "Cut into columns", "staging.tax_roll", "Owner names, PO BOX 12, PLAINVIEW NE 69153, section 6 / township 13 / range 38, tax $2,156.18."),
    ("4", "One clean parcel", "core.parcel", "parcel_uid 5001 = Excel + tax roll + map shape. Parcel 5002 belongs to the Doe Family Trust."),
    ("5", "Names split into owners", "core.owner", "John (101), Mary (102), Doe Family Trust (103), Jane - trustee (104), Robert Smith - c/o (105)."),
    ("6", "Who owns what", "core.parcel_owner", "5001: John + Mary co-owners, Robert = c/o.  5002: Trust = owner, Jane = trustee."),
    ("7", "Why they belong together", "match.candidate", "John-Mary: same parcel + same address. John-Trust: 'DOE' in trust name + same address. Trust-Jane: same parcel. John-Robert: c/o."),
    ("8", "One group = one Close Lead", "core.owner_group", "Group 101 'JOHN DOE': 5 owners, 2 parcels, 480 acres, decision maker John (score 0.733, reasons stored)."),
    ("9", "Not sure? A person decides", "match.v_review", "A Mary Doe in Denver (107) has the same name -> review. A 'merge' in match.override joins her to the group."),
]


def main(out):
    out = pathlib.Path(out)
    out.mkdir(parents=True, exist_ok=True)
    with dbconn.connect("landco_loader") as c:
        tables = c.execute("""SELECT table_schema, table_name, table_type FROM information_schema.tables
                              WHERE table_schema = ANY(%s) ORDER BY table_schema, table_type, table_name""", (SCHEMAS,)).fetchall()
        cols = {}
        for s, t, col, typ in c.execute("""SELECT table_schema, table_name, column_name, data_type FROM information_schema.columns
                                           WHERE table_schema = ANY(%s) ORDER BY ordinal_position""", (SCHEMAS,)):
            cols.setdefault(f"{s}.{t}", []).append((col, typ))
        links, pks = {}, {}
        for tbl, col, ref, refcol, kind in c.execute("""
                SELECT c.conrelid::regclass::text, a.attname, c.confrelid::regclass::text, af.attname, c.contype
                FROM pg_constraint c
                CROSS JOIN LATERAL unnest(c.conkey, coalesce(c.confkey, c.conkey)) AS k(att, fatt)
                JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.att
                LEFT JOIN pg_attribute af ON af.attrelid = c.confrelid AND af.attnum = k.fatt
                WHERE c.contype IN ('f','p') AND c.connamespace::regnamespace::text = ANY(%s)""", (SCHEMAS,)):
            if kind == "f":
                links[(tbl, col)] = f"{ref}.{refcol}"
            else:
                pks.setdefault(tbl, set()).add(col)
        counts = {}
        for s, t, _ in tables:
            counts[f"{s}.{t}"] = c.execute(f'SELECT count(*) FROM "{s}"."{t}"').fetchone()[0]

    hdr_fill = PatternFill("solid", fgColor="1F4E79")
    pk_fill = PatternFill("solid", fgColor="FFE699")
    fk_fill = PatternFill("solid", fgColor="BDD7EE")
    thin = Side(style="thin", color="BFBFBF")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    wrap = Alignment(wrap_text=True, vertical="top")
    F = lambda **k: Font(**{"name": "Arial", "size": 10, **k})

    for schema in SCHEMAS:
        wb = Workbook()
        ov = wb.active
        ov.title = "Overview"
        ov["A1"] = SCHEMA_TITLE[schema]
        ov["A1"].font = F(bold=True, size=13, color="1F4E79")
        ov["A2"] = ("Sample rows in this file are MADE-UP examples (the Doe family) to show how data moves and links. "
                    "Columns, links and row counts are real.")
        ov["A2"].font = F(italic=True, color="7F7F7F")
        ov["A4"], ov["B4"], ov["C4"], ov["D4"] = "Table / view (sheet)", "What it holds", "Type", "Rows now"
        r = 5
        sheet_tables = []
        for s, t, typ in tables:
            if s != schema:
                continue
            full = f"{s}.{t}"
            if s == "raw" and not t.startswith("keith_"):
                continue  # arthur_* tables have the same columns; listed on the overview only
            sheet_tables.append((full, typ))
        order = list(DESC)
        sheet_tables.sort(key=lambda x: order.index(x[0]) if x[0] in order else 999)
        for s, t, typ in tables:
            if s != schema:
                continue
            full = f"{s}.{t}"
            d = DESC.get(full) or DESC.get(full.replace("arthur_", "keith_"), "")
            ov.cell(r, 1, full), ov.cell(r, 2, d), ov.cell(r, 3, "view" if typ == "VIEW" else "table")
            ov.cell(r, 4, counts[full])
            r += 1
        if schema == "core":
            r += 1
            ov.cell(r, 1, "How one family flows through the database (example)").font = F(bold=True, size=12, color="1F4E79")
            r += 1
            for i, h in enumerate(("Step", "What happens", "Table", "Example"), 1):
                ov.cell(r, i, h)
            story_hdr = r
            for step in STORY:
                r += 1
                for i, v in enumerate(step, 1):
                    ov.cell(r, i, v)
        for row in ov.iter_rows(min_row=4, max_row=r):
            for cell in row:
                if cell.value is not None:
                    cell.border, cell.alignment = border, wrap
                    if not cell.font.bold:
                        cell.font = F()
        for hr in ([4] + ([story_hdr] if schema == "core" else [])):
            for i in range(1, 5):
                ov.cell(hr, i).font = F(bold=True, color="FFFFFF")
                ov.cell(hr, i).fill = hdr_fill
        for col, w in zip("ABCD", (34, 70, 10, 60 if schema == "core" else 12)):
            ov.column_dimensions[col].width = w
        if schema == "core":
            ov.column_dimensions["B"].width = 30
            ov.column_dimensions["D"].width = 90

        for full, typ in sheet_tables:
            name = full.split(".", 1)[1][:31]
            ws = wb.create_sheet(name)
            c_list = cols[full]
            ws["A1"] = f"{full}  ({'view' if typ == 'VIEW' else 'table'})"
            ws["A1"].font = F(bold=True, size=12, color="1F4E79")
            ws["A2"] = DESC.get(full, "")
            ws["A2"].font = F(italic=True)
            ws["A3"] = "Yellow = key (unique id)   Blue = links to another table (shown in row 5)"
            ws["A3"].font = F(size=9, color="7F7F7F")
            for i, (col, typ_) in enumerate(c_list, 1):
                h = ws.cell(4, i, col)
                h.font, h.fill, h.border, h.alignment = F(bold=True, color="FFFFFF"), hdr_fill, border, wrap
                ln = ws.cell(5, i, ("-> " + links[(full, col)]) if (full, col) in links else typ_)
                ln.font = F(size=9, italic=True, color="1F4E79" if (full, col) in links else "7F7F7F")
                ln.border, ln.alignment = border, wrap
                if col in pks.get(full, set()):
                    ln.fill = pk_fill
                elif (full, col) in links:
                    ln.fill = fk_fill
            samples = SAMPLES.get(full, [])
            colnames = [x[0] for x in c_list]
            unknown = {k for s in samples for k in s} - set(colnames)
            assert not unknown, (full, unknown)
            for rn, srow in enumerate(samples, 6):
                for i, col in enumerate(colnames, 1):
                    v = srow.get(col)
                    cell = ws.cell(rn, i, v)
                    cell.border, cell.alignment = border, wrap
                    mono = col in ("line",)
                    cell.font = Font(name="Consolas" if mono else "Arial", size=9 if mono else 10)
                    if col in pks.get(full, set()):
                        cell.fill = pk_fill
                    elif (full, col) in links:
                        cell.fill = fk_fill
            if not samples:
                ws.cell(6, 1, "(no example - filled later)").font = F(italic=True, color="7F7F7F")
            for i, (col, _) in enumerate(c_list, 1):
                longest = max([len(col)] + [len(str(s.get(col) or "")) for s in samples])
                ws.column_dimensions[get_column_letter(i)].width = min(max(12, longest + 2), 60)
            if "line" in colnames:
                ws.column_dimensions[get_column_letter(colnames.index("line") + 1)].width = 120
                ws.cell(8, 1, "The line is 506 characters. Owner name starts at character 29, address at 99, "
                              "city/state/ZIP at 169, legal description at 204, section/township/range at 406-412, "
                              "tax amount at 417-425 (see staging.tax_roll for the same line split into columns).").font = F(italic=True, size=9)
        f = out / f"{SCHEMA_TITLE[schema].split(' - ')[0]}_{schema}.xlsx"
        wb.save(f)
        print("saved", f, "sheets:", len(wb.sheetnames))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "client_data_model")
