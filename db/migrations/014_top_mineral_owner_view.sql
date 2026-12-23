-- 014: top 10 mineral owners on the map (Prospect D layer "Top 10 mineral owners").
-- Runs as landco_owner. Never edit after it has been applied; add 015 instead.
--
-- Who counts as a mineral owner here (agreed 23-Dec):
--   * the owners who signed an oil & gas lease or a ratification (county index grantors, deeds.lease_document);
--   * sellers who kept minerals in a land sale (deed with a mineral reservation, surface conveyed, share "all"
--     or at least 1/4, not a highway deed).
-- Left out: the State school land (leased at public auction, not through brokers), mineral claims / transfers /
-- heirship affidavits (often small shares over very large areas), and oil companies' lease or working interests.
-- Names are matched exactly after a light clean-up (case, punctuation, ETUX / ETAL / TRUSTEE ...);
-- deeds.mineral_owner_alias joins names that are the same owner but written differently.
-- Acres = land area of the owner's documents on our map shapes (quarter boxes for leases, parcels for deeds),
-- counted once even if leased again. Not net mineral acres (shares are often not stated).
-- Only documents recorded 1988 onward are on the county website; reservations cover the Tier 2 deed area only.

CREATE FUNCTION deeds.norm_owner(n text) RETURNS text LANGUAGE sql IMMUTABLE AS $f$
    SELECT btrim(regexp_replace(
             regexp_replace(
               regexp_replace(
                 regexp_replace(upper(replace(coalesce(n, ''), '&', ' AND ')), '\(.*?\)', '', 'g'),
                 '[^A-Z0-9 ]', ' ', 'g'),
               '\m(ETUX|ETAL|ETVIR|ET AL|ET UX|TRUSTEES?|CO ?TRS?|CO TRUSTEE|TRS?|AIF|CONSERVATOR|SUCC|SUCCESSOR|THE|A SINGLE (WO)?MAN|HUSBAND AND WIFE)\M',
               ' ', 'g'),
             '\s+', ' ', 'g'))
$f$;

CREATE TABLE deeds.mineral_owner_alias (
    name_key text PRIMARY KEY,          -- deeds.norm_owner() of the name as written
    owner    text NOT NULL,             -- the one owner name to use
    reason   text
);

INSERT INTO deeds.mineral_owner_alias (name_key, owner, reason) VALUES
 ('BOARD OF EDUCATIONAL LANDS AND FUNDS', 'State of Nebraska (school land)', 'State school land, written four ways'),
 ('STATE OF NEBR B E L F',               'State of Nebraska (school land)', 'State school land, written four ways'),
 ('STATE OF NEBRASKA',                   'State of Nebraska (school land)', 'State school land, written four ways'),
 ('STATE OF NEBR',                       'State of Nebraska (school land)', 'State school land, written four ways'),
 ('JOHN SAMPLE FAMILY TRUST U W O JOHN SAMPLE JPMORGAN CHASE BANK N A',
  'John Sample Family Trust', 'Same trust, trustee written two ways'),
 ('JPMORGAN CHASE BANK N A AS OF JOHN SAMPLE FAMILY TRUST UNDER WILL OF JOHN SAMPLE',
  'John Sample Family Trust', 'Same trust, trustee written two ways');

CREATE VIEW gis.v_map_top_mineral_owner AS
WITH src AS (
    -- lease and ratification signers
    SELECT n.name AS raw, 'lease'::text AS source, d.instrument_no AS doc, d.instrument_date AS doc_date, NULL::text AS share
      FROM deeds.lease_document d, unnest(d.grantors) AS n(name)
     WHERE d.category = 'oil_gas' AND d.document_kind IN ('Oil and gas lease', 'Ratification')
    UNION ALL
    -- sellers who kept minerals in a land sale
    SELECT r->>'reserved_by', 'deed reservation', i.instrument_no, i.instrument_date, r->>'share'
      FROM deeds.instrument i, jsonb_array_elements(i.ai_details->'reservations') r
     WHERE i.mineral_reservation = 'Yes'
       AND i.ai_details->>'surface_conveyed' = 'Yes'
       AND coalesce(r->>'reserved_by', '') <> ''
       AND ( (r->>'share' ~* '\mall\M|100%' AND r->>'share' !~* 'working|leasehold')
          OR EXISTS (SELECT 1 FROM regexp_matches(r->>'share', '(\d+)/(\d+)', 'g') m
                      WHERE m[2]::numeric > 0 AND m[1]::numeric / m[2]::numeric >= 0.25) )
), named AS (
    SELECT s.*, coalesce(a.owner, deeds.norm_owner(s.raw)) AS owner_key
      FROM src s LEFT JOIN deeds.mineral_owner_alias a ON a.name_key = deeds.norm_owner(s.raw)
), kept AS (
    SELECT * FROM named
     WHERE owner_key <> 'State of Nebraska (school land)'
       AND owner_key !~ '^STATE OF NEBR|EDUCATIONAL LANDS'
), shapes AS (
    SELECT k.owner_key, k.raw, k.source, k.doc, k.doc_date, k.share, q.geom
      FROM kept k JOIN gis.v_map_og_lease q
        ON k.source = 'lease' AND k.doc = ANY (string_to_array(q.documents, ', '))
    UNION ALL
    SELECT k.owner_key, k.raw, k.source, k.doc, k.doc_date, k.share, m.geom
      FROM kept k JOIN gis.v_map_mineral_reservation m
        ON k.source = 'deed reservation' AND m.deeds ~ ('(^|, )' || k.doc || ' ')
), per_owner AS (
    SELECT owner_key,
           ST_Multi(ST_CollectionExtract(ST_Union(geom), 3))                            AS geom,
           (ST_Area(ST_Union(geom)::geography) / 4046.8564224)::numeric                  AS acres,
           mode() WITHIN GROUP (ORDER BY raw)                                            AS name_on_records,
           string_agg(DISTINCT source, ' + ')                                            AS sources,
           count(DISTINCT doc)                                                           AS document_count,
           string_agg(DISTINCT doc || ' (' || coalesce(extract(year FROM doc_date)::text, '?') || ')', ', ') AS documents,
           string_agg(DISTINCT share, '; ')                                              AS mineral_share,
           min(extract(year FROM doc_date))::int                                         AS first_year,
           max(extract(year FROM doc_date))::int                                         AS last_year
      FROM shapes
     GROUP BY owner_key
), ranked AS (
    SELECT p.*, rank() OVER (ORDER BY p.acres DESC) AS owner_rank FROM per_owner p
)
SELECT owner_rank                                                        AS rank,
       lpad(owner_rank::text, 2, '0') || '. ' || name_on_records         AS owner,
       name_on_records                                                   AS owner_name,
       round(acres)::int                                                 AS acres,
       sources,
       document_count,
       documents,
       coalesce(mineral_share, 'not stated (lease signer)')              AS mineral_share,
       first_year || CASE WHEN last_year <> first_year THEN '–' || last_year ELSE '' END AS years,
       'Biggest in our records (1988 onward), not a full county list' AS note,
       geom
  FROM ranked
 WHERE owner_rank <= 10;

COMMENT ON VIEW gis.v_map_top_mineral_owner IS
  'Top 10 mineral owners in our records (lease signers + sellers who kept minerals), for the Prospect D layer "Top 10 mineral owners". See 014 header.';

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'map_reader') THEN
        GRANT SELECT ON gis.v_map_top_mineral_owner TO map_reader;
    ELSE
        RAISE NOTICE 'login map_reader does not exist: grant skipped';
    END IF;
END $$;
