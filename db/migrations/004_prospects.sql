-- 004: prospect buy outlines (PROSPECT A, PROSPECT D, PROSPECT B, PROSPECT C, ... by tier) from operator shapefiles.
-- Runs as landco_owner. Never edit after it has been applied; add 005 instead.

------------------------------------------------------------------ meta
-- Hooker County is now in scope (part of PROSPECT A is there).
INSERT INTO meta.county VALUES ('091','hooker','NE') ON CONFLICT DO NOTHING;

-- Prospect shapes are not tied to one county, so county is optional for that kind only.
ALTER TABLE meta.load_batch DROP CONSTRAINT load_batch_source_kind_check;
ALTER TABLE meta.load_batch ADD CONSTRAINT load_batch_source_kind_check
    CHECK (source_kind IN ('tax_roll','gis_parcel','district','parcel_shape','prospect_shape'));
ALTER TABLE meta.load_batch ALTER COLUMN county_fips DROP NOT NULL;
ALTER TABLE meta.load_batch ADD CONSTRAINT load_batch_county_required
    CHECK (county_fips IS NOT NULL OR source_kind = 'prospect_shape');

------------------------------------------------------------------ raw
-- The shapefile exactly as received: original coordinates (not converted) and attributes.
CREATE TABLE raw.prospect_shape (
    batch_id    bigint NOT NULL REFERENCES meta.load_batch ON DELETE CASCADE,
    row_no      integer NOT NULL,
    prj_wkt     text NOT NULL,                 -- the .prj content (coordinate system)
    attributes  jsonb NOT NULL,                -- .dbf record
    geometry    jsonb NOT NULL,                -- GeoJSON geometry in the ORIGINAL coordinate system
    PRIMARY KEY (batch_id, row_no)
);

------------------------------------------------------------------ gis
ALTER TABLE gis.area_of_interest DROP CONSTRAINT area_of_interest_kind_check;
ALTER TABLE gis.area_of_interest ADD CONSTRAINT area_of_interest_kind_check
    CHECK (kind IN ('lease_boundary','aoi','prospect','other'));

ALTER TABLE gis.area_of_interest
    ADD COLUMN prospect    text,               -- PROSPECT A, PROSPECT D, PROSPECT B, PROSPECT C
    ADD COLUMN tier        smallint CHECK (tier BETWEEN 1 AND 5),
    ADD COLUMN acres       numeric(12,1),      -- computed on an equal-area projection
    ADD COLUMN source_crs  text,               -- e.g. 'EPSG:26713 NAD27 / UTM 13N'
    ADD COLUMN batch_id    bigint REFERENCES meta.load_batch ON DELETE SET NULL,
    ADD COLUMN notes       text;

ALTER TABLE gis.area_of_interest ADD CONSTRAINT area_of_interest_prospect_tier
    CHECK (kind <> 'prospect' OR (prospect IS NOT NULL AND tier IS NOT NULL));
CREATE UNIQUE INDEX area_of_interest_prospect_tier_uq
    ON gis.area_of_interest (prospect, tier) WHERE kind = 'prospect';

-- Parcels per prospect tier (empty until the county's parcels are loaded).
CREATE VIEW gis.v_prospect_summary AS
SELECT a.prospect, a.tier, a.name, a.acres AS tier_acres,
       count(p.aoi_id)                       AS parcels,
       round(sum(p.acres * p.share_inside)) AS parcel_acres_inside
FROM gis.area_of_interest a
LEFT JOIN gis.v_parcel_in_aoi p ON p.aoi_id = a.aoi_id
WHERE a.kind = 'prospect'
GROUP BY a.prospect, a.tier, a.name, a.acres;
