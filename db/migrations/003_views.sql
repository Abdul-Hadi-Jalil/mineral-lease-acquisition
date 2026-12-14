-- 003: views and helper functions (runs as landco_owner)

-- Main owner per parcel: first-named owner (person or entity) and its group
CREATE VIEW core.v_parcel_owner_summary AS
SELECT p.parcel_uid,
       string_agg(o.name_norm, ' / ' ORDER BY x.name_position, x.capacity, o.owner_id)
           FILTER (WHERE x.capacity <> 'c_o')                                   AS owners,
       string_agg(o.name_norm, ' / ' ORDER BY o.owner_id) FILTER (WHERE x.capacity = 'c_o') AS care_of,
       (array_agg(m.group_id ORDER BY x.name_position, (x.capacity = 'owner') DESC, o.owner_id)
           FILTER (WHERE x.capacity <> 'c_o'))[1]                               AS group_id
FROM core.parcel p
JOIN core.parcel_owner x ON x.parcel_uid = p.parcel_uid AND x.active
JOIN core.owner o ON o.owner_id = x.owner_id
LEFT JOIN core.owner_group_member m ON m.owner_id = o.owner_id
GROUP BY p.parcel_uid;

-- Layer for Felt: parcels with shape, PLSS, owner, group and status
CREATE VIEW gis.v_parcel_map AS
SELECT p.parcel_uid, c.name AS county, p.parcel_id, p.plss_key, p.section, p.township, p.range,
       coalesce(p.acres_deeded, p.acres_gis) AS acres, p.irrigation_type, p.status,
       s.owners, s.care_of, s.group_id, g.label AS group_label, g.owner_count AS group_owners,
       g.parcel_count AS group_parcels, p.geom
FROM core.parcel p
JOIN meta.county c USING (county_fips)
LEFT JOIN core.v_parcel_owner_summary s USING (parcel_uid)
LEFT JOIN core.owner_group g ON g.group_id = s.group_id
WHERE p.geom IS NOT NULL;

-- Parcels inside (touching) each area of interest / lease boundary
CREATE VIEW gis.v_parcel_in_aoi AS
SELECT a.aoi_id, a.name AS aoi_name, a.kind, m.*,
       round((ST_Area(ST_Intersection(m.geom, a.geom)::geography) / nullif(ST_Area(m.geom::geography), 0))::numeric, 3)
           AS share_inside
FROM gis.area_of_interest a
JOIN gis.v_parcel_map m ON ST_Intersects(m.geom, a.geom);

-- Filter by section / township / range (any argument may be null = all)
CREATE FUNCTION gis.parcels_in_plss(p_township int, p_range int, p_section int DEFAULT NULL)
RETURNS SETOF gis.v_parcel_map LANGUAGE sql STABLE AS $$
    SELECT * FROM gis.v_parcel_map
    WHERE (p_township IS NULL OR township = p_township)
      AND (p_range IS NULL OR range = p_range)
      AND (p_section IS NULL OR section = p_section)
$$;
GRANT EXECUTE ON FUNCTION gis.parcels_in_plss(int, int, int) TO landco_loader, landco_readonly;

-- Review queue: links the matcher was not sure about
CREATE VIEW match.v_review AS
SELECT c.candidate_id, c.link_type, c.score, c.reasons, c.method,
       a.owner_id AS owner_a, a.name_norm AS name_a, a.address_key AS address_a,
       b.owner_id AS owner_b, b.name_norm AS name_b, b.address_key AS address_b
FROM match.candidate c
JOIN core.owner a ON a.owner_id = c.owner_a
JOIN core.owner b ON b.owner_id = c.owner_b
WHERE c.status = 'needs_review';

-- Group overview (for Close leads)
CREATE VIEW core.v_group AS
SELECT g.*, d.name_norm AS decision_maker, d.mail_addr_1, d.mail_city, d.mail_state, d.mail_zip5,
       (SELECT string_agg(o.name_norm, ' / ' ORDER BY o.owner_id)
        FROM core.owner_group_member m JOIN core.owner o USING (owner_id) WHERE m.group_id = g.group_id) AS members
FROM core.owner_group g
LEFT JOIN core.owner d ON d.owner_id = g.decision_maker_owner_id;

-- Back-test: tax-roll owner vs title (mineral) owner, per title finding
CREATE VIEW core.v_backtest_tax_vs_title AS
SELECT t.finding_id, p.county_fips, p.parcel_id, t.instrument_no, t.recorded_date,
       t.mineral_reservation, t.mineral_owner_name, s.owners AS tax_roll_owners,
       best.sim AS best_similarity,
       CASE WHEN t.mineral_owner_name IS NULL THEN 'no title owner entered'
            WHEN best.sim >= 0.8 THEN 'match'
            WHEN best.sim >= 0.5 THEN 'partial'
            WHEN same_group.hit THEN 'same group'
            ELSE 'no match' END AS result
FROM core.title_finding t
JOIN core.parcel p USING (parcel_uid)
LEFT JOIN core.v_parcel_owner_summary s USING (parcel_uid)
LEFT JOIN LATERAL (
    SELECT max(similarity(o.name_norm, upper(t.mineral_owner_name))) AS sim
    FROM core.parcel_owner x JOIN core.owner o USING (owner_id)
    WHERE x.parcel_uid = t.parcel_uid AND x.active AND x.capacity <> 'c_o') best ON true
LEFT JOIN LATERAL (
    SELECT bool_or(similarity(o2.name_norm, upper(t.mineral_owner_name)) >= 0.8) AS hit
    FROM core.owner_group_member m1
    JOIN core.owner_group_member m2 ON m2.group_id = m1.group_id
    JOIN core.owner o2 ON o2.owner_id = m2.owner_id
    WHERE m1.owner_id IN (SELECT owner_id FROM core.parcel_owner WHERE parcel_uid = t.parcel_uid AND active)) same_group ON true;
