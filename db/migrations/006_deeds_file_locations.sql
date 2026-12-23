-- 006: deed PDFs are now stored once per section they cover (deeds/<county>/<sec>-<twp>-<rng>/<instrument>.pdf),
-- the way the website shows them (team lead decision 16-Dec). The database records where every copy is.
-- Runs as landco_owner. Never edit after it has been applied; add 007 instead.

-- Full locations (s3://bucket/key) instead of bare keys, so a reader can open the file directly.
ALTER TABLE deeds.instrument DROP COLUMN pdf_s3_key;
ALTER TABLE deeds.instrument ADD COLUMN pdf_locations text[];   -- every copy of the scanned document
ALTER TABLE deeds.instrument RENAME COLUMN detail_s3_key TO detail_location;
ALTER TABLE deeds.search_run RENAME COLUMN s3_prefix TO pages_location;

-- The copy in this land line's section folder (NULL = no scan kept, or the line has no section).
ALTER TABLE deeds.legal ADD COLUMN pdf_location text;

-- One row per document per section folder: what is stored where.
CREATE VIEW deeds.v_document_file AS
SELECT DISTINCT ON (i.county_fips, l.section, l.township, l.range, i.instrument_no)
       i.county_fips, l.section, l.township, l.range,
       l.section || '-' || l.township || '-' || l.range AS section_folder,
       i.instrument_no, i.type_code, i.type_name, i.instrument_date, i.filing_date,
       l.pdf_location
FROM deeds.instrument i
JOIN deeds.legal l USING (county_fips, instrument_no)
WHERE l.section IS NOT NULL
ORDER BY i.county_fips, l.section, l.township, l.range, i.instrument_no, l.line_no;
