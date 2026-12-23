-- 010: lease-type documents found by the county-wide lease sweep (tools/deeds/sweep_leases.py).
--
-- Kept apart from deeds.instrument on purpose (team lead decision 23-Dec): the sweep lists every document
-- recorded in the county month by month and keeps only lease types, so it is a different source from the
-- township/section deed collection. One row per document; names and land lines are kept as lists in the row
-- so the final layout can be decided later. Loaded by tools/deeds/load_lease_sweep.py (re-runnable upsert).
-- Rights come from the deeds schema defaults (005): loader writes, readonly reads. Prospect D has no access.

CREATE TABLE deeds.lease_document (
    county_fips      char(3)     NOT NULL,
    instrument_no    text        NOT NULL,
    instrument_date  date,
    filing_date      date,
    filing_time      time,
    type_code        text        NOT NULL,
    type_name        text,
    category         text        NOT NULL CHECK (category IN ('oil_gas', 'general_lease')),
    grantors         text[]      NOT NULL DEFAULT '{}',
    grantees         text[]      NOT NULL DEFAULT '{}',
    legal            jsonb       NOT NULL DEFAULT '[]',   -- [{raw_line, section, township, range, quarters, remarks}]
    remarks          text,
    detail_location  text,                                -- s3:// path of the detail page as downloaded
    pdf_locations    text[],                              -- s3:// paths of the scan, one per section folder
    pdf_sha256       text,
    pdf_bytes        integer,
    fetched_at       timestamptz,
    source           text        NOT NULL,                -- which sweep run, e.g. 'keith lease sweep 2026-12-22'
    loaded_at        timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (county_fips, instrument_no)
);

CREATE INDEX lease_document_category_idx ON deeds.lease_document (county_fips, category, filing_date);

COMMENT ON TABLE deeds.lease_document IS
    'Lease-type documents from the county-wide lease sweep (oil & gas + general leases). Separate from deeds.instrument.';
