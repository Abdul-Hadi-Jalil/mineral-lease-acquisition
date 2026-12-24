-- 017: map view with only the already-leased parcels (the old Prospect C Tier 3 buy circle).
-- The Prospect D layer filter is per-user, so the "Already leased" layer reads this view instead
-- and cannot show any other parcel, whoever is logged in.

CREATE OR REPLACE VIEW gis.v_map_already_leased AS
SELECT *
FROM gis.v_map_parcels
WHERE already_leased = 'Yes';

COMMENT ON VIEW gis.v_map_already_leased IS
    'Already-leased parcels only (yellow layer in Prospect D). Same columns as gis.v_map_parcels.';

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'map_reader') THEN
        GRANT SELECT ON gis.v_map_already_leased TO map_reader;
    ELSE
        RAISE NOTICE 'login map_reader does not exist: grant skipped';
    END IF;
END $$;
