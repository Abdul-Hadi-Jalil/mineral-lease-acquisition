-- 020: the "Old oil & gas leases" map view with the Arthur lease companies named (Arthur O&G books 4-5, loaded
-- 31-Dec by tools/title/load_og_books.py). Same columns as 013, so Prospect D smart sync (by quarter_id) and the views
-- that use it (014, 015) are unchanged; only the company grouping gets four Arthur lessees instead of "Other":
-- Wells Petroleum, Petroventures, Kaler Oil Company, Ray T. Rader. Runs as landco_owner.

CREATE OR REPLACE VIEW gis.v_map_og_lease AS
WITH lease AS (
    SELECT d.county_fips, d.instrument_no, d.filing_date, d.legal, d.grantors,
           s.lessor, s.lessee, s.lease_date, s.primary_term, s.royalty, s.status, s.assignment,
           CASE
             WHEN lower(coalesce(s.lessee, d.grantees[1])) ~ 'company a'           THEN 'Company A'
             WHEN lower(coalesce(s.lessee, d.grantees[1])) ~ 'company b'       THEN 'Company B'
             WHEN lower(coalesce(s.lessee, d.grantees[1])) ~ 'company c'             THEN 'Company C'
             WHEN lower(coalesce(s.lessee, d.grantees[1])) ~ 'company d'            THEN 'Company D'
             WHEN lower(coalesce(s.lessee, d.grantees[1])) ~ 'company e'            THEN 'Company E'
             WHEN lower(coalesce(s.lessee, d.grantees[1])) ~ 'company f'      THEN 'Company F'
             WHEN lower(coalesce(s.lessee, d.grantees[1])) ~ 'company g'          THEN 'Company G'
             WHEN lower(coalesce(s.lessee, d.grantees[1])) ~ 'company h'            THEN 'Company H'
             WHEN lower(coalesce(s.lessee, d.grantees[1])) ~ 'wells petroleum'  THEN 'Wells Petroleum'
             WHEN lower(coalesce(s.lessee, d.grantees[1])) ~ 'petroventures'    THEN 'Petroventures'
             WHEN lower(coalesce(s.lessee, d.grantees[1])) ~ 'kaler'            THEN 'Kaler Oil Company'
             WHEN lower(coalesce(s.lessee, d.grantees[1])) ~ 'rader'            THEN 'Ray T. Rader'
             ELSE 'Other'
           END AS company
    FROM deeds.lease_document d
    JOIN deeds.v_lease_status s ON s.county_fips = d.county_fips AND s.instrument_no = d.instrument_no
), line AS (
    SELECT l.*, (x->>'section')::int AS section, (x->>'township')::int AS township, (x->>'range')::int AS range,
           (x->>'quarters' IS NULL OR x->>'quarters' ~ '(^|\s)PT\s') AS part,
           CASE WHEN x->>'quarters' IS NULL OR x->>'quarters' !~ '(NE|NW|SW|SE) 1/4' THEN ARRAY['NE','NW','SW','SE']
                ELSE array_remove(ARRAY[
                    CASE WHEN x->>'quarters' ~ 'NE 1/4' THEN 'NE' END, CASE WHEN x->>'quarters' ~ 'NW 1/4' THEN 'NW' END,
                    CASE WHEN x->>'quarters' ~ 'SW 1/4' THEN 'SW' END, CASE WHEN x->>'quarters' ~ 'SE 1/4' THEN 'SE' END], NULL)
           END AS quarters
    FROM lease l CROSS JOIN LATERAL jsonb_array_elements(l.legal) AS x
    WHERE x->>'section' IS NOT NULL AND x->>'township' IS NOT NULL AND x->>'range' IS NOT NULL
), lq AS (   -- one row per lease per quarter
    SELECT DISTINCT ON (county_fips, instrument_no, section, township, range, q)
           county_fips, instrument_no, filing_date, section, township, range, q AS quarter, part,
           company, lessor, lessee, lease_date, primary_term, royalty, status, assignment
    FROM line CROSS JOIN LATERAL unnest(quarters) AS q
    ORDER BY county_fips, instrument_no, section, township, range, q, part
), sec AS MATERIALIZED (
    SELECT p.county_fips, p.township, p.range, p.section, ST_Envelope(ST_Collect(p.geom)) AS box
    FROM core.parcel p
    WHERE p.geom IS NOT NULL
      AND (p.county_fips, p.township, p.range, p.section) IN (SELECT county_fips, township, range, section FROM lq)
    GROUP BY 1, 2, 3, 4
), quad AS (
    SELECT s.county_fips, s.township, s.range, s.section, q.name,
           ST_Multi(ST_MakeEnvelope(
               CASE WHEN q.name LIKE '_E' THEN (ST_XMin(s.box) + ST_XMax(s.box)) / 2 ELSE ST_XMin(s.box) END,
               CASE WHEN q.name LIKE 'S_' THEN ST_YMin(s.box) ELSE (ST_YMin(s.box) + ST_YMax(s.box)) / 2 END,
               CASE WHEN q.name LIKE '_E' THEN ST_XMax(s.box) ELSE (ST_XMin(s.box) + ST_XMax(s.box)) / 2 END,
               CASE WHEN q.name LIKE 'S_' THEN (ST_YMin(s.box) + ST_YMax(s.box)) / 2 ELSE ST_YMax(s.box) END,
               4326)) AS geom
    FROM sec s CROSS JOIN (VALUES ('NE'), ('NW'), ('SW'), ('SE')) AS q(name)
)
SELECT lq.county_fips || '-' || lq.section || '-' || lq.township || '-' || lq.range || '-' || lq.quarter AS quarter_id,
       lq.section || '-' || lq.township || '-' || lq.range || ' ' || lq.quarter || ' 1/4'       AS land,
       lq.section, lq.township, lq.range, lq.quarter,
       (array_agg(lq.company ORDER BY lq.filing_date DESC))[1]                                AS latest_company,
       (array_agg(extract(year FROM lq.filing_date)::int ORDER BY lq.filing_date DESC))[1]     AS latest_year,
       (array_agg(lq.status ORDER BY lq.filing_date DESC))[1]                                 AS latest_status,
       count(*)::int                                                                          AS lease_count,
       left(string_agg(
           extract(year FROM lq.filing_date)::int || ': ' || left(coalesce(lq.lessor, '?'), 80) || ' -> '
           || coalesce(lq.lessee, lq.company)
           || coalesce(', ' || nullif(lq.primary_term, ''), '') || coalesce(', royalty ' || substring(lq.royalty FROM '\d+/\d+'), '')
           || ' - ' || lq.status || coalesce('; ' || lq.assignment, '')
           || CASE WHEN lq.part THEN ' (part of this land)' ELSE '' END,
           ' | ' ORDER BY lq.filing_date), 3000)                                              AS leases,
       string_agg(lq.instrument_no, ', ' ORDER BY lq.filing_date)                             AS documents,
       qd.geom
FROM lq
JOIN quad qd ON qd.county_fips = lq.county_fips AND qd.township = lq.township AND qd.range = lq.range
            AND qd.section = lq.section AND qd.name = lq.quarter
GROUP BY lq.county_fips, lq.section, lq.township, lq.range, lq.quarter, qd.geom;

COMMENT ON VIEW gis.v_map_og_lease IS
    'Old oil & gas leases (Keith lease sweep + Arthur O&G books 4-5) per quarter section, for the Prospect D layer. Quarter boxes are approximate.';

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'map_reader') THEN
        GRANT SELECT ON gis.v_map_og_lease TO map_reader;
    ELSE
        RAISE NOTICE 'login map_reader does not exist: grant skipped';
    END IF;
END $$;
