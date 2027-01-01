-- 019: mineral runsheets per section (title work step 2, Phase B). Approved by the user 31-Dec.
--
-- deeds.runsheet_line           one row per recorded document in a section's chain, in date order. Built from the
--                               tract index rows (018) and, where the document itself was read by the AI, from that
--                               reading (Arthur deed books 7-8, Arthur O&G books 4-5, Keith online deeds): who to
--                               whom, what was conveyed (surface / minerals / share) and any mineral reservation.
-- deeds.mineral_owner_current   the current mineral owners of a section as worked out from its runsheet, with the
--                               owner's last filing date for the dormant mineral screen (Neb. Rev. Stat. 57-229).
-- Both are rebuilt per run_label by tools/title/build_runsheets.py (delete + insert of that run). The AI answers
-- themselves stay in S3 (county-scans/_ai/...); document_ref / details point to them.
-- Rights come from the deeds schema defaults (005): loader writes, readonly reads. Prospect D has no access.

CREATE TABLE deeds.runsheet_line (
    runsheet_line_id bigserial   PRIMARY KEY,
    run_label        text        NOT NULL,                -- which build, e.g. 'rs-20261231'
    county_fips      char(3)     NOT NULL,
    township         smallint    NOT NULL,                -- north
    range            smallint    NOT NULL,                -- west
    section          smallint    NOT NULL CHECK (section BETWEEN 1 AND 36),
    seq              integer     NOT NULL,                -- order in the chain (filing date, then index position)
    filing_date      date,
    instrument_date  date,
    book             text,
    page             text,
    kind             text,                                -- document kind as read / grouped
    grantor          text,
    grantee          text,
    tract            text,                                -- the land in the section this document covers
    conveys          text,                                -- surface and minerals / surface only / minerals only / royalty / none / unclear
    mineral_share    text,                                -- share of the minerals conveyed, as written (e.g. '1/2')
    reservation      text,                                -- minerals reserved or excepted by this document, who + share
    source           text        NOT NULL CHECK (source IN ('index', 'og_book', 'deed_book', 'keith_online')),
    index_row_id     bigint      REFERENCES deeds.tract_index_row ON DELETE SET NULL,
    document_ref     text,                                -- the document read: lease_document id, deed instrument no or S3 answer key
    details          jsonb,                               -- other answers of the reading
    needs_review     boolean     NOT NULL DEFAULT false,
    review_reason    text,
    built_at         timestamptz NOT NULL DEFAULT now(),
    UNIQUE (run_label, county_fips, township, range, section, seq)
);
CREATE INDEX runsheet_line_land_idx ON deeds.runsheet_line (county_fips, township, range, section, run_label);
CREATE INDEX runsheet_line_book_idx ON deeds.runsheet_line (county_fips, book, page);

COMMENT ON TABLE deeds.runsheet_line IS
    'Mineral runsheet per section: every recorded document in date order with what it conveyed (title step 2).';

CREATE TABLE deeds.mineral_owner_current (
    run_label          text        NOT NULL,
    county_fips        char(3)     NOT NULL,
    township           smallint    NOT NULL,
    range              smallint    NOT NULL,
    section            smallint    NOT NULL CHECK (section BETWEEN 1 AND 36),
    tract              text        NOT NULL DEFAULT '',   -- part of the section ('' = whole section)
    owner              text        NOT NULL,
    share_text         text,                              -- share as worked out, e.g. '1/2 of 1/4'
    share              numeric(9,6) CHECK (share > 0 AND share <= 1),
    net_mineral_acres  numeric(10,2),
    severed            boolean,                           -- minerals owned apart from the surface
    from_ref           text,                              -- the document that gave this owner the interest
    last_filing        date,                              -- last date this owner recorded anything on the interest
    dormant_screen     text        NOT NULL CHECK (dormant_screen IN ('candidate', 'active', 'unknown', 'not severed')),
    reason             text,
    needs_review       boolean     NOT NULL DEFAULT true,
    built_at           timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_label, county_fips, township, range, section, tract, owner)
);
CREATE INDEX mineral_owner_current_owner_idx ON deeds.mineral_owner_current (owner);

COMMENT ON TABLE deeds.mineral_owner_current IS
    'Current mineral owners per section from the runsheet, with the dormant mineral screen (57-229, 23 years). '
    'A screen only - a title attorney confirms before any action.';
