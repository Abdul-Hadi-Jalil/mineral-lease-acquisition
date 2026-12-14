"""Build the canonical (core) tables from the latest parsed batch of each file type.
Safe to re-run: everything is an upsert keyed on natural keys.

  core.parcel           one row per (county, parcel_id): Excel + tax roll + state shape
  core.parcel_building  buildings (the Excel repeats a parcel once per building)
  core.owner            normalised owners (person / trust / llc / ...)
  core.parcel_owner     parcel <-> owner edges with capacity
"""
import sys

from psycopg import sql

import dbconn
import names

LATEST = """
CREATE TEMP TABLE latest ON COMMIT DROP AS
SELECT DISTINCT ON (county_fips, source_kind) batch_id, county_fips, source_kind
FROM meta.load_batch WHERE status = 'parsed' AND county_fips IS NOT NULL   -- prospect shapes have no county
ORDER BY county_fips, source_kind, batch_id DESC;
"""

PARCELS = """
CREATE TEMP TABLE g ON COMMIT DROP AS
SELECT DISTINCT ON (s.county_fips, s.parcel_id) s.*
FROM staging.gis_parcel s JOIN latest l ON l.batch_id = s.batch_id
ORDER BY s.county_fips, s.parcel_id, s.row_no;

CREATE TEMP TABLE t ON COMMIT DROP AS
SELECT DISTINCT ON (s.county_fips, s.parcel_id) s.*
FROM staging.tax_roll s JOIN latest l ON l.batch_id = s.batch_id
ORDER BY s.county_fips, s.parcel_id, s.line_no;

-- section-township-range found inside the legal description, kept only when it fits this area
ALTER TABLE t ADD COLUMN l_sec int, ADD COLUMN l_twp int, ADD COLUMN l_rng int;
UPDATE t SET l_sec = (extra->'legal_str'->>'section')::int, l_twp = (extra->'legal_str'->>'township')::int,
             l_rng = (extra->'legal_str'->>'range')::int
WHERE (extra->'legal_str'->>'section')::int BETWEEN 1 AND 36
  AND (extra->'legal_str'->>'township')::int BETWEEN 9 AND 22
  AND (extra->'legal_str'->>'range')::int BETWEEN 30 AND 45;

CREATE TEMP TABLE sh ON COMMIT DROP AS
SELECT s.county_fips, s.parcel_id, max(s.state_pid) AS state_pid, sum(s.acres_gis) AS acres_gis,
       ST_Multi(ST_CollectionExtract(ST_Union(s.geom), 3))::geometry(MultiPolygon,4326) AS geom,
       max(s.batch_id) AS batch_id
FROM staging.parcel_shape s JOIN latest l ON l.batch_id = s.batch_id
WHERE s.parcel_id IS NOT NULL AND s.geom IS NOT NULL
GROUP BY 1, 2;

UPDATE core.parcel p SET in_tax_roll = false, in_gis_export = false
WHERE p.county_fips IN (SELECT county_fips FROM latest);

INSERT INTO core.parcel AS p (
    county_fips, parcel_id, state_pid, geo_location, situs_address, situs_city, legal_description,
    section, township, range, range_dir, acres_deeded, acres_gis, irrigation_type, property_class,
    total_value, taxing_district, school_district, tax_year, tax_amount, deed_book, deed_page,
    last_sale_date, last_sale_amount, in_tax_roll, in_gis_export, geom, first_batch_id, last_batch_id)
SELECT county_fips, parcel_id, sh.state_pid, g.geo_location,
       coalesce(g.situs_address, t.situs), g.situs_city,
       coalesce(g.legal_description, t.legal_description),
       -- Excel columns first, then the tax-roll positions, then section-township-range written
       -- inside the legal description (e.g. "15-17-38 ..."; Arthur fills only this one)
       coalesce(nullif(g.section,0), nullif(t.section,0), t.l_sec),
       coalesce(nullif(g.township,0), nullif(t.township,0), t.l_twp),
       coalesce(nullif(g.range,0), nullif(t.range,0), t.l_rng),
       coalesce(g.range_dir, CASE WHEN coalesce(nullif(g.range,0), nullif(t.range,0), t.l_rng) IS NOT NULL THEN 'W' END),
       nullif(g.acres, 0), sh.acres_gis, g.irrigation_type, g.property_class, g.total_value,
       g.taxing_district, g.school_district, t.tax_year, t.tax_amount, g.deed_book, g.deed_page,
       g.sale_date, g.sale_amount, t.parcel_id IS NOT NULL, g.parcel_id IS NOT NULL, sh.geom,
       greatest(g.batch_id, t.batch_id), greatest(g.batch_id, t.batch_id)
FROM g FULL JOIN t USING (county_fips, parcel_id)
LEFT JOIN sh USING (county_fips, parcel_id)
ON CONFLICT (county_fips, parcel_id) DO UPDATE SET
    state_pid = EXCLUDED.state_pid, geo_location = EXCLUDED.geo_location,
    situs_address = EXCLUDED.situs_address, situs_city = EXCLUDED.situs_city,
    legal_description = EXCLUDED.legal_description, section = EXCLUDED.section,
    township = EXCLUDED.township, range = EXCLUDED.range, range_dir = EXCLUDED.range_dir,
    acres_deeded = EXCLUDED.acres_deeded, acres_gis = EXCLUDED.acres_gis,
    irrigation_type = EXCLUDED.irrigation_type, property_class = EXCLUDED.property_class,
    total_value = EXCLUDED.total_value, taxing_district = EXCLUDED.taxing_district,
    school_district = EXCLUDED.school_district, tax_year = EXCLUDED.tax_year,
    tax_amount = EXCLUDED.tax_amount, deed_book = EXCLUDED.deed_book, deed_page = EXCLUDED.deed_page,
    last_sale_date = EXCLUDED.last_sale_date, last_sale_amount = EXCLUDED.last_sale_amount,
    in_tax_roll = EXCLUDED.in_tax_roll, in_gis_export = EXCLUDED.in_gis_export, geom = EXCLUDED.geom,
    last_batch_id = EXCLUDED.last_batch_id, updated_at = now();

INSERT INTO core.parcel_building AS b (parcel_uid, appraisal_id, year_built, floor_area,
    building_cost_new, style_1, style_2, condition, quality)
SELECT DISTINCT ON (p.parcel_uid, s.record->>'Appraisal ID') p.parcel_uid, s.record->>'Appraisal ID',
       nullif(s.record->>'Year Built','')::numeric::smallint, nullif(s.record->>'Floor Area','')::numeric,
       nullif(s.record->>'Building Cost New','')::numeric, s.record->>'Style 1', s.record->>'Style 2',
       s.record->>'Condition', s.record->>'Quality'
FROM staging.gis_parcel s JOIN latest l ON l.batch_id = s.batch_id
JOIN core.parcel p ON p.county_fips = s.county_fips AND p.parcel_id = s.parcel_id
WHERE coalesce(s.record->>'Appraisal ID','') NOT IN ('', '0')
ORDER BY p.parcel_uid, s.record->>'Appraisal ID', s.row_no
ON CONFLICT (parcel_uid, appraisal_id) DO UPDATE SET year_built = EXCLUDED.year_built,
    floor_area = EXCLUDED.floor_area, building_cost_new = EXCLUDED.building_cost_new,
    style_1 = EXCLUDED.style_1, style_2 = EXCLUDED.style_2, condition = EXCLUDED.condition,
    quality = EXCLUDED.quality;
"""

# Counties that have the state parcel layer but no county files yet (e.g. McPherson, Lincoln before
# their records arrive): parcels come from the state layer alone, with its own attributes. They keep
# in_tax_roll = in_gis_export = false; when the county files arrive the main upsert above fills them in.
SHAPE_ONLY_COUNTIES = """
SELECT l.county_fips, c.name, l.batch_id FROM latest l JOIN meta.county c USING (county_fips)
WHERE l.source_kind = 'parcel_shape'
  AND NOT EXISTS (SELECT 1 FROM latest x WHERE x.county_fips = l.county_fips
                  AND x.source_kind IN ('tax_roll', 'gis_parcel'))
ORDER BY 1
"""

SHAPE_ONLY_PARCELS = """
INSERT INTO core.parcel AS p (
    county_fips, parcel_id, state_pid, situs_address, situs_city, legal_description,
    section, township, range, range_dir, acres_deeded, acres_gis, property_class, total_value,
    taxing_district, school_district, deed_book, deed_page, last_sale_date, last_sale_amount,
    in_tax_roll, in_gis_export, geom, first_batch_id, last_batch_id)
SELECT DISTINCT ON (s.parcel_id)
       s.county_fips, s.parcel_id, sh.state_pid,
       nullif(trim(f->>'Situs_Address'), ''), nullif(trim(f->>'Ph_City'), ''),
       nullif(trim(f->>'Legal_Description'), ''),
       -- section-township-range: the legal description wins when it names exactly one (the state fields
       -- have typos, e.g. McPherson "14-20-33" stored as range 30, Hooker fields mostly empty); when it
       -- names several sections the state field is kept, unless the state field is out of range
       CASE WHEN use_legal THEN lg.ls
            WHEN f->>'Sect' ~ '^\\d+$' AND (f->>'Sect')::int BETWEEN 1 AND 36 THEN (f->>'Sect')::int END,
       CASE WHEN use_legal THEN lg.lt
            WHEN f->>'Twn' ~ '^\\d+$' AND (f->>'Twn')::int BETWEEN 9 AND 30 THEN (f->>'Twn')::int END,
       CASE WHEN use_legal THEN lg.lr
            WHEN f->>'Rng' ~ '^\\d+$' AND (f->>'Rng')::int BETWEEN 25 AND 45 THEN (f->>'Rng')::int END,
       CASE WHEN use_legal OR (f->>'Rng' ~ '^\\d+$' AND (f->>'Rng')::int BETWEEN 25 AND 45)
            THEN coalesce(nullif(trim(f->>'Rng_Direction'), ''), 'W') END,
       nullif(nullif(f->>'Acres_Deeded', '')::numeric, 0), sh.acres_gis,
       nullif(trim(f->>'Property_Parcel_Type'), ''),
       nullif(nullif(f->>'Total_Assessed_Value', '')::numeric, 0),
       nullif(trim(f->>'TAXDIST'), ''), nullif(trim(f->>'School_District_Name'), ''),
       -- deed reference: "2022~05141" (year~instrument) or "18, 574" (book, page)
       nullif(trim(split_part(translate(f->>'Source_Document', '~', ','), ',', 1)), ''),
       nullif(trim(split_part(translate(f->>'Source_Document', '~', ','), ',', 2)), ''),
       CASE WHEN f->>'Sales_Date' ~ '^-?\\d+$'
             AND to_timestamp((f->>'Sales_Date')::bigint / 1000.0)::date <= current_date
            THEN to_timestamp((f->>'Sales_Date')::bigint / 1000.0)::date END,   -- epoch ms; future dates dropped
       CASE WHEN nullif(f->>'Sales_Value', '')::numeric > 100 THEN (f->>'Sales_Value')::numeric END,  -- $1 = nominal
       false, false, sh.geom, s.batch_id, s.batch_id
FROM staging.parcel_shape s
JOIN {raw} r ON r.batch_id = s.batch_id AND r.row_no = s.row_no
JOIN sh ON sh.county_fips = s.county_fips AND sh.parcel_id = s.parcel_id
CROSS JOIN LATERAL (SELECT r.feature->'properties' AS f) x
-- every valid S-T-R written in the legal: "T.21 R.32 S.30" (twp, rng, sec) or "14-20-33" (sec-twp-rng)
CROSS JOIN LATERAL (
    SELECT count(DISTINCT (q.s, q.t, q.r)) AS n,
           (array_agg(q.s ORDER BY q.o))[1] AS ls, (array_agg(q.t ORDER BY q.o))[1] AS lt,
           (array_agg(q.r ORDER BY q.o))[1] AS lr
    FROM (SELECT m[3]::int AS s, m[1]::int AS t, m[2]::int AS r, 1 AS o
          FROM regexp_matches(coalesce(f->>'Legal_Description', ''),
                              'T\\.?\\s?(\\d{{1,2}})N?\\s*R\\.?\\s?(\\d{{1,2}})W?\\s*S\\.?\\s?(\\d{{1,2}})', 'g') m
          UNION ALL
          SELECT m[1]::int, m[2]::int, m[3]::int, 2
          FROM regexp_matches(coalesce(f->>'Legal_Description', ''),
                              '(?:^|[^0-9.])(\\d{{1,2}})-(\\d{{1,2}})-(\\d{{1,2}})(?=[^0-9]|$)', 'g') m
          UNION ALL   -- "ALL SECTION 36 T.21 R.33", "S.16 T.21 R.32" (sec, twp, rng)
          SELECT m[1]::int, m[2]::int, m[3]::int, 3
          FROM regexp_matches(coalesce(f->>'Legal_Description', ''),
                              '(?:SECTION|SEC\\.?|\\mS\\.)\\s?(\\d{{1,2}})\\s+T\\.?\\s?(\\d{{1,2}})N?\\s*R\\.?\\s?(\\d{{1,2}})', 'g') m
          UNION ALL   -- "21 32 S16" (twp rng S-sec)
          SELECT m[3]::int, m[1]::int, m[2]::int, 4
          FROM regexp_matches(coalesce(f->>'Legal_Description', ''),
                              '(?:^|[^0-9.])(\\d{{1,2}})\\s+(\\d{{1,2}})\\s+S(\\d{{1,2}})(?=[^0-9]|$)', 'g') m) q
    WHERE q.s BETWEEN 1 AND 36 AND q.t BETWEEN 9 AND 30 AND q.r BETWEEN 25 AND 45) lg
CROSS JOIN LATERAL (
    SELECT (f->>'Sect' ~ '^\\d+$' AND f->>'Twn' ~ '^\\d+$' AND f->>'Rng' ~ '^\\d+$'
            AND (f->>'Sect')::int BETWEEN 1 AND 36 AND (f->>'Twn')::int BETWEEN 9 AND 30
            AND (f->>'Rng')::int BETWEEN 25 AND 45) AS st_ok) sv
CROSS JOIN LATERAL (SELECT (lg.n = 1 OR (lg.n > 1 AND NOT coalesce(sv.st_ok, false))) AS use_legal) ul
WHERE s.batch_id = %s AND s.parcel_id IS NOT NULL
ORDER BY s.parcel_id, s.row_no
ON CONFLICT (county_fips, parcel_id) DO UPDATE SET
    state_pid = EXCLUDED.state_pid, situs_address = EXCLUDED.situs_address, situs_city = EXCLUDED.situs_city,
    legal_description = EXCLUDED.legal_description, section = EXCLUDED.section, township = EXCLUDED.township,
    range = EXCLUDED.range, range_dir = EXCLUDED.range_dir, acres_deeded = EXCLUDED.acres_deeded,
    acres_gis = EXCLUDED.acres_gis, property_class = EXCLUDED.property_class, total_value = EXCLUDED.total_value,
    taxing_district = EXCLUDED.taxing_district, school_district = EXCLUDED.school_district,
    deed_book = EXCLUDED.deed_book, deed_page = EXCLUDED.deed_page, last_sale_date = EXCLUDED.last_sale_date,
    last_sale_amount = EXCLUDED.last_sale_amount, geom = EXCLUDED.geom,
    last_batch_id = EXCLUDED.last_batch_id, updated_at = now()
"""

# owner names: tax roll (current billing names) first, Excel export when the parcel is not on the roll
NAME_SOURCE = """
SELECT p.parcel_uid, CASE WHEN t.parcel_id IS NOT NULL THEN 'tax_roll' ELSE 'gis_export' END,
       coalesce(t.owner_name_1, g.owner_name_1), CASE WHEN t.parcel_id IS NOT NULL THEN t.owner_name_2 ELSE g.owner_name_2 END,
       CASE WHEN t.parcel_id IS NOT NULL THEN t.mail_addr_1 ELSE g.mail_addr_1 END,
       CASE WHEN t.parcel_id IS NOT NULL THEN t.mail_addr_2 ELSE g.mail_addr_2 END,
       coalesce(t.mail_city, g.mail_city), coalesce(t.mail_state, g.mail_state), coalesce(t.mail_zip, g.mail_zip),
       greatest(t.batch_id, g.batch_id)
FROM core.parcel p
LEFT JOIN t USING (county_fips, parcel_id)
LEFT JOIN g USING (county_fips, parcel_id)
WHERE p.county_fips IN (SELECT county_fips FROM latest)
  AND coalesce(t.owner_name_1, g.owner_name_1) IS NOT NULL
"""

OWNER_COLS = ["owner_type", "name_raw", "name_norm", "first_name", "middle_name", "last_name", "suffix",
              "entity_name", "mail_addr_1", "mail_addr_2", "mail_city", "mail_state", "mail_zip5", "address_key"]

OWNERS = """
INSERT INTO core.owner (""" + ", ".join(OWNER_COLS) + """)
SELECT DISTINCT ON (name_norm, address_key) """ + ", ".join(OWNER_COLS) + """
FROM o ORDER BY name_norm, address_key, name_position
ON CONFLICT (name_norm, address_key) DO UPDATE SET owner_type = EXCLUDED.owner_type,
    first_name = EXCLUDED.first_name, middle_name = EXCLUDED.middle_name,
    last_name = EXCLUDED.last_name, suffix = EXCLUDED.suffix, entity_name = EXCLUDED.entity_name;

UPDATE core.parcel_owner SET active = false
WHERE source IN ('tax_roll','gis_export')
  AND parcel_uid IN (SELECT parcel_uid FROM core.parcel WHERE county_fips IN (SELECT county_fips FROM latest));

INSERT INTO core.parcel_owner (parcel_uid, owner_id, capacity, source, name_position, active,
                               first_batch_id, last_batch_id)
SELECT DISTINCT ON (o.parcel_uid, w.owner_id, o.capacity, o.source)
       o.parcel_uid, w.owner_id, o.capacity, o.source, o.name_position, true, o.batch_id, o.batch_id
FROM o JOIN core.owner w USING (name_norm, address_key)
ORDER BY o.parcel_uid, w.owner_id, o.capacity, o.source, o.name_position
ON CONFLICT (parcel_uid, owner_id, capacity, source) DO UPDATE SET active = true,
    name_position = EXCLUDED.name_position, last_batch_id = EXCLUDED.last_batch_id;

UPDATE core.owner SET canonical_owner_id = owner_id WHERE canonical_owner_id IS NULL;

-- remove owner records that are no longer on any parcel (e.g. a name the parser now reads
-- differently) unless something else already points at them (skip trace, Close, title, manual fix)
CREATE TEMP TABLE orphan ON COMMIT DROP AS
SELECT o.owner_id FROM core.owner o
WHERE NOT EXISTS (SELECT 1 FROM core.parcel_owner x WHERE x.owner_id = o.owner_id AND x.active)
  AND NOT EXISTS (SELECT 1 FROM core.skip_trace_result s WHERE s.owner_id = o.owner_id)
  AND NOT EXISTS (SELECT 1 FROM core.phone s WHERE s.owner_id = o.owner_id)
  AND NOT EXISTS (SELECT 1 FROM core.email s WHERE s.owner_id = o.owner_id)
  AND NOT EXISTS (SELECT 1 FROM core.relative s WHERE o.owner_id IN (s.owner_id, s.related_owner_id))
  AND NOT EXISTS (SELECT 1 FROM core.title_finding s WHERE s.owner_id = o.owner_id)
  AND NOT EXISTS (SELECT 1 FROM crm.close_contact s WHERE s.owner_id = o.owner_id)
  AND NOT EXISTS (SELECT 1 FROM crm.call_outcome s WHERE s.owner_id = o.owner_id)
  AND NOT EXISTS (SELECT 1 FROM match.override s WHERE o.owner_id IN (s.owner_a, s.owner_b));
UPDATE core.owner_group SET decision_maker_owner_id = NULL
WHERE decision_maker_owner_id IN (SELECT owner_id FROM orphan);
DELETE FROM core.parcel_owner WHERE owner_id IN (SELECT owner_id FROM orphan);
DELETE FROM core.owner WHERE owner_id IN (SELECT owner_id FROM orphan);
"""


def main():
    with dbconn.connect("landco_loader") as conn, conn.transaction():
        cur = conn.cursor()
        cur.execute(LATEST)
        cur.execute(PARCELS)
        for fips, county, batch in cur.execute(SHAPE_ONLY_COUNTIES).fetchall():
            q = sql.SQL(SHAPE_ONLY_PARCELS).format(raw=sql.Identifier("raw", f"{county}_parcel_shape"))
            n = cur.execute(q, (batch,)).rowcount
            print(f"shape-only parcels (no county files yet): {county} {n}")
        rows = cur.execute(NAME_SOURCE).fetchall()
        recs = []
        for uid, src, n1, n2, a1, a2, city, st, z, batch in rows:
            for o in names.parse_parcel_names(n1, n2, a1, a2, city, st, z):
                recs.append([uid, src, batch, o["capacity"], o["name_position"]] + [o.get(c) for c in OWNER_COLS])
        cur.execute("""CREATE TEMP TABLE o (parcel_uid bigint, source text, batch_id bigint, capacity text,
                       name_position smallint, """ + ", ".join(f"{c} text" for c in OWNER_COLS) + ") ON COMMIT DROP")
        with cur.copy("COPY o FROM STDIN") as cp:
            for r in recs:
                cp.write_row(r)
        cur.execute(OWNERS)
        stats = cur.execute("""
            SELECT (SELECT count(*) FROM core.parcel),
                   (SELECT count(*) FROM core.parcel WHERE geom IS NOT NULL),
                   (SELECT count(*) FROM core.parcel WHERE in_tax_roll AND in_gis_export),
                   (SELECT count(*) FROM core.parcel_building),
                   (SELECT count(*) FROM core.owner),
                   (SELECT count(*) FROM core.parcel_owner WHERE active)""").fetchone()
        print("parcels=%s with_shape=%s in_both_files=%s buildings=%s owners=%s parcel_owner_links=%s" % stats)
        for r in cur.execute("SELECT owner_type, count(*) FROM core.owner GROUP BY 1 ORDER BY 2 DESC"):
            print("  owner type", r)
        for r in cur.execute("SELECT capacity, count(*) FROM core.parcel_owner WHERE active GROUP BY 1 ORDER BY 2 DESC"):
            print("  capacity", r)
        print("parcels with no owner link:", cur.execute(
            "SELECT count(*) FROM core.parcel p WHERE NOT EXISTS (SELECT 1 FROM core.parcel_owner x WHERE x.parcel_uid=p.parcel_uid AND x.active)").fetchone()[0])


if __name__ == "__main__":
    sys.exit(main())
