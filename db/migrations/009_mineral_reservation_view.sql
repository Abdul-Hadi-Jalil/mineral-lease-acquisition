-- 009: parcels whose minerals are split from the surface, for the "Mineral reservation" map layer (client 22-Dec).
-- Runs as landco_owner. Never edit after it has been applied; add 010 instead.
--
-- Source: deeds the AI marked mineral_reservation = 'Yes' (008). Left out: highway right-of-way deeds to or from the
-- State of Nebraska roads / transportation department - the minerals kept there lie only under the road strip.
-- Land: each deed's index lines (section, township, range, quarters) -> parcels. There is no section grid yet, so a
-- section's outline is the box around the parcels that carry that section number, split into four quarter boxes.
-- A parcel matches a quarter with >= 10 acres or >= 10% of the parcel inside (same rule as v_map_parcels).
-- Lines marked "PT" (part of) cannot be narrowed further: the parcel is flagged and "match" says to check the deed.
-- Only areas whose deeds were collected are covered (Prospect C Tier 2, 1988 onward): no row here = not checked.

CREATE VIEW gis.v_map_mineral_reservation AS
WITH res AS (
    SELECT i.county_fips, i.instrument_no, i.instrument_date, i.type_name, i.needs_review, i.ai_details
    FROM deeds.instrument i
    WHERE i.mineral_reservation = 'Yes'
      AND NOT EXISTS (
          SELECT 1 FROM deeds.party pa
          WHERE pa.county_fips = i.county_fips AND pa.instrument_no = i.instrument_no
            AND pa.name ~* 'STATE OF NEBRASKA|DEP(T\.?|ARTMENT) OF (ROADS|TRANSPORTATION)')
), line AS (
    SELECT r.county_fips, r.instrument_no, l.section, l.township, l.range,
           (l.quarters IS NULL OR l.quarters ~ '(^|\s)PT\s') AS part,
           CASE WHEN l.quarters IS NULL OR l.quarters !~ '(NE|NW|SW|SE) 1/4' THEN ARRAY['NE','NW','SW','SE']
                ELSE array_remove(ARRAY[
                    CASE WHEN l.quarters ~ 'NE 1/4' THEN 'NE' END, CASE WHEN l.quarters ~ 'NW 1/4' THEN 'NW' END,
                    CASE WHEN l.quarters ~ 'SW 1/4' THEN 'SW' END, CASE WHEN l.quarters ~ 'SE 1/4' THEN 'SE' END], NULL)
           END AS quarters
    FROM res r
    JOIN deeds.legal l ON l.county_fips = r.county_fips AND l.instrument_no = r.instrument_no
    WHERE l.section IS NOT NULL AND l.township IS NOT NULL AND l.range IS NOT NULL
), sec AS MATERIALIZED (
    SELECT p.county_fips, p.township, p.range, p.section, ST_Envelope(ST_Collect(p.geom)) AS box
    FROM core.parcel p
    WHERE p.geom IS NOT NULL
      AND (p.county_fips, p.township, p.range, p.section) IN
          (SELECT county_fips, township, range, section FROM line)
    GROUP BY 1, 2, 3, 4
), quad AS MATERIALIZED (
    SELECT s.county_fips, s.township, s.range, s.section, q.name,
           ST_MakeEnvelope(CASE WHEN q.name LIKE '_E' THEN (ST_XMin(s.box) + ST_XMax(s.box)) / 2 ELSE ST_XMin(s.box) END,
                           CASE WHEN q.name LIKE 'S_' THEN ST_YMin(s.box) ELSE (ST_YMin(s.box) + ST_YMax(s.box)) / 2 END,
                           CASE WHEN q.name LIKE '_E' THEN ST_XMax(s.box) ELSE (ST_XMin(s.box) + ST_XMax(s.box)) / 2 END,
                           CASE WHEN q.name LIKE 'S_' THEN (ST_YMin(s.box) + ST_YMax(s.box)) / 2 ELSE ST_YMax(s.box) END,
                           4326) AS geom
    FROM sec s CROSS JOIN (VALUES ('NE'), ('NW'), ('SW'), ('SE')) AS q(name)
), hit AS MATERIALIZED (
    SELECT DISTINCT p.parcel_uid, li.county_fips, li.instrument_no,
           CASE WHEN NOT li.part AND cardinality(li.quarters) = 4 THEN 1
                WHEN NOT li.part THEN 2 ELSE 3 END AS match_rank
    FROM line li
    JOIN quad qd ON qd.county_fips = li.county_fips AND qd.township = li.township
                AND qd.range = li.range AND qd.section = li.section AND qd.name = ANY (li.quarters)
    JOIN core.parcel p ON p.county_fips = li.county_fips AND p.geom IS NOT NULL AND ST_Intersects(p.geom, qd.geom)
    WHERE (ST_Area(ST_Intersection(p.geom, qd.geom)::geography) / 4046.8564224) >= 10
       OR ST_Area(ST_Intersection(p.geom, qd.geom)) >= 0.10 * ST_Area(p.geom)
), holder AS (
    SELECT DISTINCT r.county_fips, r.instrument_no, x->>'reserved_by' AS reserved_by, x->>'share' AS share
    FROM res r CROSS JOIN LATERAL jsonb_array_elements(r.ai_details->'reservations') AS x
)
SELECT m.parcel_uid,
       m.owners                                                        AS surface_owner,
       m.acres::double precision                                       AS acres,
       m.parcel_id,
       m.section, m.township, m.range,
       left(string_agg(DISTINCT hd.reserved_by, '; '), 1000)           AS mineral_holder,
       left(string_agg(DISTINCT hd.share, '; '), 500)                  AS mineral_share,
       string_agg(DISTINCT h.instrument_no || ' (' || extract(year FROM r.instrument_date) || ')', ', ') AS deeds,
       string_agg(DISTINCT initcap(r.type_name), ', ')                 AS document_type,
       CASE min(h.match_rank) WHEN 1 THEN 'Whole section in deed'
                              WHEN 2 THEN 'Quarter in deed'
                              ELSE 'Part of the section - check the deed' END AS match,
       CASE WHEN bool_or(r.needs_review) THEN 'Yes' ELSE 'No' END       AS needs_review,
       m.geom
FROM hit h
JOIN res r   ON r.county_fips = h.county_fips AND r.instrument_no = h.instrument_no
LEFT JOIN holder hd ON hd.county_fips = h.county_fips AND hd.instrument_no = h.instrument_no
JOIN gis.v_parcel_map m ON m.parcel_uid = h.parcel_uid
GROUP BY m.parcel_uid, m.owners, m.acres, m.parcel_id, m.section, m.township, m.range, m.geom
;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'map_reader') THEN
        GRANT SELECT ON gis.v_map_mineral_reservation TO map_reader;
    ELSE
        RAISE NOTICE 'login map_reader does not exist: grant skipped';
    END IF;
END $$;
