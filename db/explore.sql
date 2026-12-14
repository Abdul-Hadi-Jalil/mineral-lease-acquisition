-- Starter queries for pgAdmin (read-only user). Run one at a time:
-- put the cursor on a query and press F5 (or select it and press F5).

-- 1. What files were loaded, and when
SELECT batch_id, county_fips, source_kind, file_name, row_count, status, loaded_at
FROM meta.load_batch ORDER BY batch_id;

-- 2. Parcels: 20 examples
SELECT county_fips, parcel_id, plss_key, acres_deeded, total_value, tax_amount, situs_address, legal_description
FROM core.parcel LIMIT 20;

-- 3. How many parcels per county, and how many have a map shape
SELECT county_fips, count(*) AS parcels, count(geom) AS with_shape FROM core.parcel GROUP BY 1;

-- 4. Owners by type (person, trust, llc, ...)
SELECT owner_type, count(*) FROM core.owner GROUP BY 1 ORDER BY 2 DESC;

-- 5. One parcel and everyone on it, with their role
SELECT p.parcel_id, o.owner_type, o.name_raw, o.name_norm, x.capacity, o.mail_addr_1, o.mail_city, o.mail_state
FROM core.parcel p
JOIN core.parcel_owner x USING (parcel_uid)
JOIN core.owner o USING (owner_id)
WHERE p.parcel_id = (SELECT parcel_id FROM core.parcel WHERE county_fips = '101' ORDER BY parcel_id LIMIT 1 OFFSET 100);

-- 6. The biggest owner groups (families / households) with members and decision maker
SELECT group_id, label, owner_count, parcel_count, round(total_acres) AS acres,
       decision_maker, decision_maker_score, score_signals, members
FROM core.v_group ORDER BY total_acres DESC NULLS LAST LIMIT 20;

-- 7. Why owners were linked (pick a group_id from query 6)
SELECT c.link_type, c.score, c.reasons, a.name_norm AS owner_a, b.name_norm AS owner_b
FROM match.candidate c
JOIN core.owner a ON a.owner_id = c.owner_a
JOIN core.owner b ON b.owner_id = c.owner_b
WHERE c.status = 'auto_accepted'
  AND c.owner_a IN (SELECT owner_id FROM core.owner_group_member
                    WHERE group_id = (SELECT group_id FROM core.owner_group ORDER BY total_acres DESC NULLS LAST LIMIT 1));

-- 8. Links waiting for a person to check
SELECT * FROM match.v_review ORDER BY score DESC LIMIT 50;

-- 9. Parcels in township 13, range 38 (section/township/range filter)
SELECT parcel_id, plss_key, acres, owners, group_label FROM gis.parcels_in_plss(13, 38) LIMIT 50;

-- 10. Map: run this, then click the eye/map icon on the "geom" column header
SELECT parcel_id, owners, acres, geom FROM gis.v_parcel_map WHERE township = 13 AND range = 38 LIMIT 300;
