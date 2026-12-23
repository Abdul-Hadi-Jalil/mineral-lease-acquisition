-- 007: one clean view for the web map, and the only object the map_reader login may read.
-- Runs as landco_owner. Never edit after it has been applied; add 008 instead.
--
-- Why not gis.v_parcel_map: The map tool leaves out its numeric "acres" column, so acres is double precision here.
-- A parcel counts as inside an outline with >= 10 acres or >= 10% of the parcel inside
-- (same rule as db/loader/build_prospect_report.py - keep the two in step).

CREATE VIEW gis.v_map_parcels AS
WITH overlap AS MATERIALIZED (
    SELECT p.parcel_uid, a.kind, a.prospect, a.tier,
           round(coalesce(p.acres_deeded, p.acres_gis), 1) AS parcel_acres,
           round((ST_Area(ST_Intersection(p.geom, a.geom)::geography) / 4046.8564224)::numeric, 1) AS acres_inside
    FROM gis.area_of_interest a
    JOIN core.parcel p ON ST_Intersects(p.geom, a.geom)
    WHERE a.kind IN ('prospect', 'lease_boundary')
), inside AS MATERIALIZED (
    SELECT * FROM overlap
    WHERE acres_inside >= 10 OR (parcel_acres > 0 AND acres_inside >= 0.10 * parcel_acres)
), best AS (      -- innermost tier (tiers are nested: Tier 1 is the core)
    SELECT DISTINCT ON (parcel_uid) parcel_uid, prospect, tier
    FROM inside WHERE kind = 'prospect'
    ORDER BY parcel_uid, tier, prospect
), leased AS (
    SELECT DISTINCT parcel_uid FROM inside WHERE kind = 'lease_boundary'
)
SELECT m.parcel_uid,
       m.owners                                                   AS owner,
       m.acres::double precision                                  AS acres,
       CASE m.county WHEN 'mcpherson' THEN 'McPherson' ELSE initcap(m.county) END AS county,
       m.parcel_id,
       m.section, m.township, m.range,
       b.prospect,
       'Tier ' || b.tier                                          AS tier,
       CASE WHEN l.parcel_uid IS NULL THEN 'No' ELSE 'Yes' END    AS already_leased,
       m.group_label                                              AS owner_group,
       m.group_parcels                                            AS parcels_in_group,
       m.geom
FROM gis.v_parcel_map m
LEFT JOIN best b   ON b.parcel_uid = m.parcel_uid
LEFT JOIN leased l ON l.parcel_uid = m.parcel_uid;

-- The map_reader login is created by hand (its password is in Secrets Manager: landco/db/map_reader).
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'map_reader') THEN
        GRANT USAGE ON SCHEMA gis TO map_reader;
        REVOKE ALL ON gis.v_parcel_map FROM map_reader;
        GRANT SELECT ON gis.v_map_parcels TO map_reader;
    ELSE
        RAISE NOTICE 'login map_reader does not exist: grants skipped';
    END IF;
END $$;
