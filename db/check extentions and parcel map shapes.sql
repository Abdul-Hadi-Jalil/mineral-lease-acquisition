-- check if postgis is installed
SELECT postgis_full_version();

-- check which extentions are installed
SELECT extname, extversion FROM pg_extension;

-- To check that the parcel map shapes are actually stored
SELECT count(*) FROM core.parcel WHERE geom IS NOT NULL;

-- This returns every parcel in Township 17, Range 38, Section 15
SELECT * FROM gis.parcels_in_plss(17, 38, 15);