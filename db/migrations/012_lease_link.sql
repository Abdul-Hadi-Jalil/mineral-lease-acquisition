-- 012: links between oil & gas leases and the documents that later act on them (assignment, release, ratification,
-- cancellation, subordination), plus each lease's own recording reference. Written by tools/deeds/link_leases.py.
-- Runs as landco_owner. Never edit after it has been applied; add 013 instead.

-- The county stamps on the document itself (book/page or instrument), the lessee's own lease numbers and State
-- lease numbers, read by tools/deeds/extract_lease_refs.py and loaded by link_leases.py.
-- {"recordings": [{county, book, page, instrument_no, filed_date}], "company_lease_numbers": [], "state_lease_numbers": [], ...}
ALTER TABLE deeds.lease_document ADD COLUMN recording_refs jsonb;

CREATE TABLE deeds.lease_link (
    county_fips            char(3) NOT NULL,
    lease_instrument_no    text    NOT NULL,   -- the lease
    related_instrument_no  text    NOT NULL,   -- the document acting on it
    link_type              text    NOT NULL CHECK (link_type IN
                               ('assignment', 'release', 'ratification', 'cancellation', 'subordination')),
    match_method           text    NOT NULL CHECK (match_method IN
                               ('book_page', 'company_lease_no', 'state_lease_no', 'owner_land_company',
                                'company_land')),
    confidence             text    NOT NULL CHECK (confidence IN ('exact', 'likely', 'possible')),
    detail                 text,               -- what matched, e.g. 'Book 79 Page 64'
    linked_at              timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (county_fips, lease_instrument_no, related_instrument_no),
    FOREIGN KEY (county_fips, lease_instrument_no) REFERENCES deeds.lease_document (county_fips, instrument_no),
    FOREIGN KEY (county_fips, related_instrument_no) REFERENCES deeds.lease_document (county_fips, instrument_no)
);
CREATE INDEX lease_link_related_idx ON deeds.lease_link (county_fips, related_instrument_no);

COMMENT ON TABLE deeds.lease_link IS
    'Lease -> later document (assignment, release, ...). confidence: exact = recording/lease number, '
    'likely = owner + land + company, possible = company + land only (multi-lease documents).';

-- One row per lease with its status on record. "Term ended" is from the dates only: a lease can continue past its
-- term if a well produces, and we have no production data - the wording says so.
CREATE VIEW deeds.v_lease_status AS
WITH l AS (
    SELECT d.county_fips, d.instrument_no, d.filing_date,
           d.ai_details->>'lessor' AS lessor, d.ai_details->>'lessee' AS lessee,
           d.ai_details->>'lease_date' AS lease_date, d.ai_details->>'primary_term' AS primary_term,
           d.ai_details->>'royalty' AS royalty, d.ai_summary,
           substring(d.ai_details->>'term_end' FROM '(\d{4})-\d{2}-\d{2}')::int AS term_end_year
    FROM deeds.lease_document d
    WHERE d.document_kind IN ('Oil and gas lease', 'Memorandum of lease')
), k AS (
    SELECT k.county_fips, k.lease_instrument_no, k.link_type, k.confidence, k.related_instrument_no,
           r.filing_date AS related_date, r.ai_details->'transfer'->>'to' AS transfer_to
    FROM deeds.lease_link k
    JOIN deeds.lease_document r ON r.county_fips = k.county_fips AND r.instrument_no = k.related_instrument_no
), s AS (
    SELECT l.*,
        (SELECT k.link_type || '|' || k.confidence || '|' || extract(year FROM k.related_date) || '|' ||
                coalesce(k.transfer_to, '')
         FROM k WHERE k.county_fips = l.county_fips AND k.lease_instrument_no = l.instrument_no
                  AND k.link_type IN ('release', 'cancellation')
         ORDER BY (k.confidence = 'exact') DESC, k.related_date DESC LIMIT 1) AS ended_by,
        (SELECT k.link_type || '|' || k.confidence || '|' || extract(year FROM k.related_date) || '|' ||
                coalesce(k.transfer_to, '')
         FROM k WHERE k.county_fips = l.county_fips AND k.lease_instrument_no = l.instrument_no
                  AND k.link_type = 'assignment'
         ORDER BY k.related_date DESC, (k.confidence = 'exact') DESC LIMIT 1) AS last_assignment,
        (SELECT string_agg(k.link_type || ' ' || k.related_instrument_no || ' (' || k.confidence || ')', '; '
                           ORDER BY k.related_date)
         FROM k WHERE k.county_fips = l.county_fips AND k.lease_instrument_no = l.instrument_no) AS history
    FROM l
)
SELECT county_fips, instrument_no, filing_date, lessor, lessee, lease_date, primary_term, royalty, term_end_year,
       CASE
         WHEN ended_by IS NOT NULL THEN
           initcap(split_part(ended_by, '|', 1)) || ' recorded ' || split_part(ended_by, '|', 3)
           || CASE split_part(ended_by, '|', 2) WHEN 'exact' THEN '' ELSE ' (' || split_part(ended_by, '|', 2) || ' match)' END
         WHEN term_end_year IS NOT NULL AND term_end_year < extract(year FROM now()) THEN
           'Term ended about ' || term_end_year || ', no release recorded'
         ELSE 'Open on record'
       END AS status,
       CASE WHEN last_assignment IS NOT NULL THEN
           'Assigned ' || split_part(last_assignment, '|', 3)
           || CASE WHEN split_part(last_assignment, '|', 4) <> '' THEN ' to ' || left(split_part(last_assignment, '|', 4), 120) ELSE '' END
           || CASE split_part(last_assignment, '|', 2) WHEN 'exact' THEN '' ELSE ' (' || split_part(last_assignment, '|', 2) || ' match)' END
       END AS assignment,
       history,
       ai_summary
FROM s;

COMMENT ON VIEW deeds.v_lease_status IS
    'One row per oil & gas lease: status from linked releases/cancellations, else from the term dates; last assignment.';
