-- 011: AI summaries of the oil & gas lease documents, kept in the same row (like 008 for the deeds).
-- Runs as landco_owner. Never edit after it has been applied; add 012 instead.
-- Written by tools/deeds/summarize_leases.py, loaded by tools/deeds/load_lease_summaries.py.
-- Only the answers people filter on get their own column; everything else the model returns is in ai_details
-- (lessor, lessee, lease date, primary term, term end, royalty, land, acres, which lease it refers to, transfer).

ALTER TABLE deeds.lease_document
    ADD COLUMN ai_summary     text,         -- plain-English summary of the document
    ADD COLUMN document_kind  text,         -- what the document really is (the county type can be wrong)
    ADD COLUMN needs_review   boolean,      -- scan hard to read or answer uncertain: a person should check
    ADD COLUMN ai_details     jsonb,        -- all other answers
    ADD COLUMN ai_model       text,         -- model that wrote the summary
    ADD COLUMN ai_date        timestamptz;  -- when

-- Summary columns are filled together or not at all.
ALTER TABLE deeds.lease_document ADD CONSTRAINT lease_document_ai_complete CHECK (
    (ai_summary IS NULL AND document_kind IS NULL AND needs_review IS NULL
         AND ai_details IS NULL AND ai_model IS NULL AND ai_date IS NULL)
 OR (ai_summary IS NOT NULL AND document_kind IS NOT NULL AND needs_review IS NOT NULL
         AND ai_details IS NOT NULL AND ai_model IS NOT NULL AND ai_date IS NOT NULL));

CREATE INDEX lease_document_kind_idx ON deeds.lease_document (document_kind) WHERE document_kind IS NOT NULL;
