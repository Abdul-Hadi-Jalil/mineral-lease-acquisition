"""Load county files into raw (untouched) and staging (parsed). Safe to re-run.

usage:  python load_files.py <file or folder> [...]

Recognised files (county taken from the file name):
  <County>_RealTaxesExport_*.txt        -> raw.<county>_tax_roll     -> staging.tax_roll
  <county>_GISExport_Parcel_*.xlsx      -> raw.<county>_gis_parcel   -> staging.gis_parcel
  <county>_GISExport_DistrictData_*.xlsx-> raw.<county>_district     -> staging.district_levy
  parcels_<County>_<fips>.geojson       -> raw.<county>_parcel_shape -> staging.parcel_shape

Each file is fingerprinted (SHA-256). A file already in meta.load_batch is skipped,
so loading the same file twice never duplicates anything. One transaction per file.
"""
import datetime as dt
import decimal
import hashlib
import json
import pathlib
import re
import sys

import openpyxl
from psycopg import sql

import dbconn
import taxroll_layout as TL

PATTERNS = [
    (re.compile(r"^(?P<c>[a-z]+)_realtaxesexport_.*\.txt$", re.I), "tax_roll"),
    (re.compile(r"^(?P<c>[a-z]+)_gisexport_parcel_.*\.xlsx$", re.I), "gis_parcel"),
    (re.compile(r"^(?P<c>[a-z]+)_gisexport_districtdata_.*\.xlsx$", re.I), "district"),
    (re.compile(r"^parcels_(?P<c>[a-z]+)_\d{3}\.geojson$", re.I), "parcel_shape"),
]
RAW_SUFFIX = {"tax_roll": "_tax_roll", "gis_parcel": "_gis_parcel", "district": "_district",
              "parcel_shape": "_parcel_shape"}


def classify(p):
    for rx, kind in PATTERNS:
        m = rx.match(p.name)
        if m:
            return m.group("c").lower(), kind
    return None, None


def jsonable(v):
    if isinstance(v, (dt.datetime, dt.date, dt.time)):
        return v.isoformat()
    if isinstance(v, decimal.Decimal):
        return float(v)
    return v


def num(v):
    if v in (None, ""):
        return None
    try:
        return decimal.Decimal(str(v).replace(",", "").replace("$", "").strip())
    except decimal.InvalidOperation:
        return None


def small(v):
    n = num(v)
    return int(n) if n is not None else None


def text(v):
    if v is None:
        return None
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    s = str(v).strip()
    return s or None


def date(v):
    if v in (None, ""):
        return None
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y", "%Y%m%d"):
        try:
            return dt.datetime.strptime(str(v).strip(), fmt).date()
        except ValueError:
            pass
    return None


# ------------------------------------------------------------------ readers
def read_xlsx(p):
    ws = openpyxl.load_workbook(p, read_only=True, data_only=True).active
    rows = ws.iter_rows(values_only=True)
    header = [str(h).strip() for h in next(rows)]
    for n, r in enumerate(rows, start=1):
        if all(v in (None, "") for v in r):
            continue
        yield n, {h: jsonable(v) for h, v in zip(header, r)}


def gis_parcel_row(fips, rec):
    g = rec.get
    return dict(
        county_fips=fips, parcel_id=text(g("Parcel Identification")),
        geo_location=text(g("Geographical Location")),
        situs_address=text(g("Situs Address")), situs_city=text(g("Situs City")),
        owner_name_1=text(g("Title/Deed Name 1")), owner_name_2=text(g("Title/Deed Name 2")),
        mail_addr_1=text(g("Title/Deed Address 1")), mail_addr_2=text(g("Title/Deed Address 2")),
        mail_city=text(g("Title/Deed City")), mail_state=text(g("Title/Deed State")),
        mail_zip=text(g("Title/Deed Zip")), legal_description=text(g("Legal Description")),
        section=small(g("Legal Section")), township=small(g("Legal Township")),
        range=small(g("Legal Range")), range_dir=text(g("Legal Direction")),
        acres=num(g("Legal Acres")), irrigation_type=text(g("Irrigation Type")),
        total_value=num(g("C/W Build+Other+Land")), land_value=num(g("C/W Land + Lot Values")),
        agland_value=num(g("C/W Agland Value")), building_value=num(g("C/W Dwelling/Building")),
        other_value=num(g("C/W Other Improvemnts")), property_class=text(g("Classification Code")),
        taxing_district=text(g("Taxing District")), district_description=text(g("District Description")),
        school_district=text(g("School District Name")), deed_book=text(g("Title/Deed Book")),
        deed_page=text(g("Title/Deed Page")), sale_date=date(g("Title/Deed Sale Date")),
        sale_amount=num(g("Title/Deed Sale Amt")), last_update=date(g("Last Update Date")),
        record=json.dumps(rec),
    )


def district_row(fips, rec):
    g = rec.get
    return dict(
        county_fips=fips, tax_year=small(g("Tax Year")), district=text(g("District")),
        district_description=text(g("District Description")), district_levy=num(g("District Levy")),
        authority=text(g("Authority")), authority_description=text(g("Authority Description")),
        authority_levy=num(g("Authority Levy")), fund=text(g("Fund")),
        fund_description=text(g("Fund Description")), fund_levy=num(g("Fund Levy")),
    )


# ------------------------------------------------------------------ db helpers
def insert_rows(cur, table, rows):
    """rows: list of dicts with the same keys. Uses COPY for speed."""
    if not rows:
        return
    cols = list(rows[0].keys())
    q = sql.SQL("COPY {} ({}) FROM STDIN").format(
        sql.SQL(table), sql.SQL(", ").join(map(sql.Identifier, cols)))
    with cur.copy(q) as cp:
        for r in rows:
            cp.write_row([r[c] for c in cols])


def load_file(conn, p):
    county, kind = classify(p)
    if not kind:
        print(f"skip (not a known file type): {p.name}")
        return
    data = p.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    with conn.transaction():
        cur = conn.cursor()
        row = cur.execute("SELECT county_fips FROM meta.county WHERE name=%s", (county,)).fetchone()
        if not row:
            raise SystemExit(f"unknown county '{county}' in {p.name}")
        fips = row[0]
        if cur.execute("SELECT batch_id FROM meta.load_batch WHERE file_sha256=%s", (sha,)).fetchone():
            print(f"already loaded, skipped: {p.name}")
            return
        cur.execute("SELECT meta.ensure_county_raw(%s)", (county,))
        batch = cur.execute(
            """INSERT INTO meta.load_batch (county_fips, source_kind, file_name, file_sha256, file_bytes)
               VALUES (%s,%s,%s,%s,%s) RETURNING batch_id""",
            (fips, kind, p.name, sha, len(data))).fetchone()[0]
        raw_table = f"raw.{county}{RAW_SUFFIX[kind]}"

        if kind == "tax_roll":
            lines = [l for l in data.decode("latin-1").splitlines() if l.strip()]
            bad = [n for n, l in enumerate(lines, 1) if len(l) != TL.LINE_LENGTH]
            if bad:
                raise SystemExit(f"{p.name}: {len(bad)} lines are not {TL.LINE_LENGTH} chars (first: line {bad[0]})")
            insert_rows(cur, raw_table, [dict(batch_id=batch, line_no=n, line=l) for n, l in enumerate(lines, 1)])
            rows = [dict(batch_id=batch, line_no=n, county_fips=fips, **TL.parse(l)) for n, l in enumerate(lines, 1)]
            for r in rows:
                r["parcel_id"] = TL.shape_parcel_id(fips, r["parcel_id"])
            insert_rows(cur, "staging.tax_roll", rows)
            count = len(lines)

        elif kind in ("gis_parcel", "district"):
            recs = list(read_xlsx(p))
            insert_rows(cur, raw_table, [dict(batch_id=batch, row_no=n, record=json.dumps(r)) for n, r in recs])
            if kind == "gis_parcel":
                insert_rows(cur, "staging.gis_parcel",
                            [dict(batch_id=batch, row_no=n, **gis_parcel_row(fips, r)) for n, r in recs])
            else:
                insert_rows(cur, "staging.district_levy",
                            [dict(batch_id=batch, row_no=n, **district_row(fips, r)) for n, r in recs])
            count = len(recs)

        else:  # parcel_shape
            feats = json.loads(data)["features"]
            insert_rows(cur, raw_table, [dict(batch_id=batch, row_no=n, feature=json.dumps(f))
                                         for n, f in enumerate(feats, 1)])
            cur.execute(sql.SQL("""
                INSERT INTO staging.parcel_shape (batch_id, row_no, county_fips, parcel_id, state_pid, acres_gis, geom)
                SELECT batch_id, row_no, %s,
                       nullif(trim(feature->'properties'->>'Parcel_ID'), ''),
                       nullif(trim(feature->'properties'->>'State_PID'), ''),
                       nullif(feature->'properties'->>'GIS_Acres', '')::numeric,
                       CASE WHEN feature->'geometry' IS NOT NULL AND feature->>'geometry' <> 'null' THEN
                         ST_Multi(ST_CollectionExtract(ST_MakeValid(
                           ST_SetSRID(ST_GeomFromGeoJSON(feature->>'geometry'), 4326)), 3)) END
                FROM {} WHERE batch_id = %s""").format(sql.SQL(raw_table)), (fips, batch))
            count = len(feats)

        cur.execute("UPDATE meta.load_batch SET row_count=%s, status='parsed' WHERE batch_id=%s", (count, batch))
        print(f"loaded: {p.name} -> batch {batch}, {count} rows ({kind}, {county})")


def main(args):
    files = []
    for a in args:
        p = pathlib.Path(a)
        files += sorted(p.iterdir()) if p.is_dir() else [p]
    with dbconn.connect("landco_loader") as conn:
        for p in files:
            if p.is_file():
                load_file(conn, p)


if __name__ == "__main__":
    main(sys.argv[1:])
