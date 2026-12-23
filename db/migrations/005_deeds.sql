-- 005: county deed records (Register of Deeds index from the state deeds website) + pointers to scanned PDFs.
-- Runs as landco_owner. Never edit after it has been applied; add 006 instead.
-- The scanned PDFs and raw pages live in the private S3 bucket landco-documents-<account>; only keys are stored here.

-- The owner role cannot create schemas itself; the master user creates it owned by landco_owner (as in 001).
RESET ROLE;
CREATE SCHEMA IF NOT EXISTS deeds AUTHORIZATION landco_owner;
SET LOCAL ROLE landco_owner;
GRANT USAGE ON SCHEMA deeds TO landco_loader, landco_readonly;
ALTER DEFAULT PRIVILEGES FOR ROLE landco_owner IN SCHEMA deeds
    GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE ON TABLES TO landco_loader;
ALTER DEFAULT PRIVILEGES FOR ROLE landco_owner IN SCHEMA deeds
    GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO landco_loader;
ALTER DEFAULT PRIVILEGES FOR ROLE landco_owner IN SCHEMA deeds
    GRANT SELECT ON TABLES TO landco_readonly;

-- One search on the website (a whole township, or one section) and what it returned.
CREATE TABLE deeds.search_run (
    run_id         bigserial PRIMARY KEY,
    county_fips    text NOT NULL REFERENCES meta.county,
    township       smallint NOT NULL,          -- e.g. 15 (North)
    range          smallint NOT NULL,          -- e.g. 39 (West)
    section        smallint,                   -- NULL = whole township
    searched_at    timestamptz NOT NULL,
    records_found  integer NOT NULL,           -- the site's "N Records Found"
    records_saved  integer NOT NULL,           -- rows we collected (must equal records_found)
    s3_prefix      text NOT NULL,              -- where the raw result pages are kept
    UNIQUE NULLS NOT DISTINCT (county_fips, township, range, section, searched_at)
);

-- One recorded document.
CREATE TABLE deeds.instrument (
    county_fips     text NOT NULL REFERENCES meta.county,
    instrument_no   text NOT NULL,             -- e.g. 2025-01669
    instrument_date date,                      -- signed
    filing_date     date,                      -- recorded at the county
    filing_time     time,
    type_code       text NOT NULL,             -- e.g. MIND (from the results list)
    type_name       text,                      -- e.g. MINERAL DEED (from the detail page)
    remarks         text,                      -- clerk's instrument remarks
    detail_s3_key   text,                      -- raw detail page
    pdf_s3_key      text,                      -- scanned document (NULL = not downloaded / type not wanted)
    pdf_sha256      text,
    pdf_bytes       integer,
    fetched_at      timestamptz NOT NULL,
    PRIMARY KEY (county_fips, instrument_no)
);
CREATE INDEX instrument_type_idx ON deeds.instrument (type_code);

-- Every legal-description line of a document (one document can cover many sections).
CREATE TABLE deeds.legal (
    county_fips    text NOT NULL,
    instrument_no  text NOT NULL,
    line_no        smallint NOT NULL,
    section        smallint,
    township       smallint,
    range          smallint,
    quarters       text,                       -- e.g. 'NE 1/4 NW 1/4 SW 1/4 SE 1/4', 'PT NE 1/4'
    remarks        text,                       -- e.g. '1/8 INT IN ALL,OTHER'
    raw_line       text NOT NULL,              -- the line exactly as shown
    PRIMARY KEY (county_fips, instrument_no, line_no),
    FOREIGN KEY (county_fips, instrument_no) REFERENCES deeds.instrument ON DELETE CASCADE
);
CREATE INDEX legal_str_idx ON deeds.legal (county_fips, township, range, section);

-- Grantors and grantees, in the order shown.
CREATE TABLE deeds.party (
    county_fips    text NOT NULL,
    instrument_no  text NOT NULL,
    role           text NOT NULL CHECK (role IN ('grantor','grantee')),
    position       smallint NOT NULL,
    name           text NOT NULL,              -- as written by the clerk, e.g. 'OSPREY RESOURCES,INC'
    PRIMARY KEY (county_fips, instrument_no, role, position),
    FOREIGN KEY (county_fips, instrument_no) REFERENCES deeds.instrument ON DELETE CASCADE
);
CREATE INDEX party_name_idx ON deeds.party (name);

-- Which search returned which document (lets us check counts against the site).
CREATE TABLE deeds.search_hit (
    run_id         bigint NOT NULL REFERENCES deeds.search_run ON DELETE CASCADE,
    county_fips    text NOT NULL,
    instrument_no  text NOT NULL,
    PRIMARY KEY (run_id, instrument_no)
);
