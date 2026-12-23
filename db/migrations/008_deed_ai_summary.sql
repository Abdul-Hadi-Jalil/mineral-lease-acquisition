-- 008: AI summaries of the scanned deeds, kept in the same row as the document (decision 21-Dec).
-- Runs as landco_owner. Never edit after it has been applied; add 009 instead.
-- Written by tools/deeds/summarize_deeds.py. Only the two answers people filter on get their own column;
-- everything else the model returns is in ai_details.

ALTER TABLE deeds.instrument
    ADD COLUMN ai_summary          text,         -- plain-English summary of the document
    ADD COLUMN mineral_reservation text          -- does the document reserve or except minerals?
        CHECK (mineral_reservation IN ('Yes', 'No', 'Unclear')),
    ADD COLUMN needs_review        boolean,      -- scan hard to read or answer uncertain: a person should check
    ADD COLUMN ai_details          jsonb,        -- document kind, reservation wording/share/term, lease terms, ...
    ADD COLUMN ai_model            text,         -- model that wrote the summary
    ADD COLUMN ai_date             timestamptz;  -- when

-- Summary columns are filled together or not at all.
ALTER TABLE deeds.instrument ADD CONSTRAINT instrument_ai_complete CHECK (
    (ai_summary IS NULL AND mineral_reservation IS NULL AND needs_review IS NULL
         AND ai_details IS NULL AND ai_model IS NULL AND ai_date IS NULL)
 OR (ai_summary IS NOT NULL AND mineral_reservation IS NOT NULL AND needs_review IS NOT NULL
         AND ai_details IS NOT NULL AND ai_model IS NOT NULL AND ai_date IS NOT NULL));

CREATE INDEX instrument_reservation_idx ON deeds.instrument (mineral_reservation)
    WHERE mineral_reservation IS NOT NULL;
