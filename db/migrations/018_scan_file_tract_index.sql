-- 018: county record scans received from the client, and the rows read from the tract index pages.
--
-- Title work step 1 (digitise the tract indexes). Approved by the user 30-Dec.
-- deeds.scan_file       one row per file copied into S3 (county-scans/<county>/received-<date>/...).
--                       Every index row points back to a file + page + line, so this is the file register.
-- deeds.tract_index_row one row per line on a tract index page, as read by the AI (each page read twice;
--                       both reads kept, agree/flags show what a person must check).
-- Rights come from the deeds schema defaults (005): loader writes, readonly reads. Prospect D has no access.
-- Loaded by tools/title/register_scans.py and tools/title/read_tract_index.py (re-runnable upserts).

CREATE TABLE deeds.scan_file (
    s3_key         text        PRIMARY KEY,               -- key inside the documents bucket
    county         text        NOT NULL CHECK (county IN ('keith', 'arthur')),
    received_date  date        NOT NULL,                  -- the date in the received-YYYY-MM-DD folder
    source_folder  text        NOT NULL,                  -- the client's shared folder it came from
    file_kind      text        NOT NULL CHECK (file_kind IN
                       ('tract_index', 'deed_book', 'og_book', 'raw_scan', 'client_spreadsheet', 'unknown')),
    record_county  text        CHECK (record_county IN ('keith', 'arthur')),  -- county the records are about
    township       text,                                  -- e.g. '16N-38W' for tract index files
    book           text,                                  -- e.g. 'Deed 7', 'O&G 4' for complete books
    file_name      text        NOT NULL,
    bytes          bigint      NOT NULL,
    pages          integer,                               -- approximate page count (PDFs only)
    sha256         char(64)    NOT NULL,
    duplicate_of   text        REFERENCES deeds.scan_file (s3_key),  -- same sha256 as an earlier file
    notes          text,
    loaded_at      timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX scan_file_sha_idx  ON deeds.scan_file (sha256);
CREATE INDEX scan_file_kind_idx ON deeds.scan_file (record_county, file_kind, township);

COMMENT ON TABLE deeds.scan_file IS
    'County record scan files received from the client and stored in S3 (file register for the title work).';

CREATE TABLE deeds.tract_index_row (
    row_id              bigserial   PRIMARY KEY,
    s3_key              text        NOT NULL REFERENCES deeds.scan_file (s3_key),
    page_no             integer     NOT NULL,             -- page inside the PDF, from 1
    line_no             integer     NOT NULL,             -- line on that page, from 1, top to bottom
    county              text        NOT NULL CHECK (county IN ('keith', 'arthur')),
    township            text,                             -- e.g. '16N'
    range               text,                             -- e.g. '38W'
    section             integer     CHECK (section BETWEEN 1 AND 36),
    tract               text,                             -- quarter / lot / description as written
    instrument_type     text,                             -- as written, e.g. 'WD', 'OGL', 'Rel'
    book                text,
    page                text,
    instrument_date     date,
    instrument_date_raw text,                             -- the date exactly as written
    filing_date         date,
    filing_date_raw     text,
    grantor             text,
    grantee             text,
    remarks             text,
    read1               jsonb       NOT NULL,             -- first AI read of this line
    read2               jsonb,                            -- second AI read (null if the line was missing)
    agree               boolean,                          -- true if both reads match on the key fields
    flags               text[]      NOT NULL DEFAULT '{}', -- e.g. {'reads_differ','unreadable','date_invalid'}
    reviewed            boolean     NOT NULL DEFAULT false, -- a person checked a flagged line
    model               text        NOT NULL,
    run_label           text        NOT NULL,             -- which run, e.g. 'test 2026-12-30'
    loaded_at           timestamptz NOT NULL DEFAULT now(),
    UNIQUE (s3_key, page_no, line_no, run_label)
);

CREATE INDEX tract_index_row_land_idx ON deeds.tract_index_row (county, township, range, section);
CREATE INDEX tract_index_row_book_idx ON deeds.tract_index_row (county, book, page);

COMMENT ON TABLE deeds.tract_index_row IS
    'Lines read by the AI from the county tract index page images; each page read twice, flags for review.';
