-- 015: top 10 mineral owners - rank by the acres written in the documents (014 used the map-shape area,
-- which runs 10-55% high: section outlines are boxes around parcels and part-quarters light up whole quarters).
-- Runs as landco_owner. Never edit after it has been applied; add 016 instead.
-- Lease acres = "gross acres" from the AI summary; deed reservations (no acres stated) = map area of the parcels.
-- A document whose land lies 50%+ inside a bigger document of the same owner is a re-lease and is counted once.
-- The map area stays as the last column (map_acres) for reference. Grant to map_reader carries over (same view).

CREATE OR REPLACE VIEW gis.v_map_top_mineral_owner AS
WITH src AS (
    -- lease and ratification signers
    SELECT n.name AS raw, 'lease'::text AS source, d.instrument_no AS doc, d.instrument_date AS doc_date, NULL::text AS share,
           nullif(replace(substring(d.ai_details->>'gross_acres' FROM '([0-9][0-9,]*\.?[0-9]*)'), ',', ''), '')::numeric AS stated_acres
      FROM deeds.lease_document d, unnest(d.grantors) AS n(name)
     WHERE d.category = 'oil_gas' AND d.document_kind IN ('Oil and gas lease', 'Ratification')
    UNION ALL
    -- sellers who kept minerals in a land sale
    SELECT r->>'reserved_by', 'deed reservation', i.instrument_no, i.instrument_date, r->>'share', NULL::numeric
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
    SELECT k.owner_key, k.raw, k.source, k.doc, k.doc_date, k.share, k.stated_acres, q.geom
      FROM kept k JOIN gis.v_map_og_lease q
        ON k.source = 'lease' AND k.doc = ANY (string_to_array(q.documents, ', '))
    UNION ALL
    SELECT k.owner_key, k.raw, k.source, k.doc, k.doc_date, k.share, k.stated_acres, m.geom
      FROM kept k JOIN gis.v_map_mineral_reservation m
        ON k.source = 'deed reservation' AND m.deeds ~ ('(^|, )' || k.doc || ' ')
), per_doc AS (
    -- one shape per owner per document; acres as written in the document, else the map area
    SELECT owner_key, doc, min(raw) AS raw, min(source) AS source, min(doc_date) AS doc_date, min(share) AS share,
           ST_Union(geom) AS geom,
           coalesce(max(stated_acres), ST_Area(ST_Union(geom)::geography) / 4046.8564224) AS doc_acres
      FROM shapes GROUP BY owner_key, doc
), counted AS (
    -- a document whose land is mostly (50%+) inside a bigger document of the same owner is a re-lease: count it once
    SELECT d.*, NOT EXISTS (
             SELECT 1 FROM per_doc b
              WHERE b.owner_key = d.owner_key AND b.doc <> d.doc
                AND (b.doc_acres > d.doc_acres OR (b.doc_acres = d.doc_acres AND b.doc < d.doc))
                AND ST_Area(ST_Intersection(b.geom, d.geom)) >= 0.5 * ST_Area(d.geom)) AS counts
      FROM per_doc d
), per_owner AS (
    SELECT owner_key,
           ST_Multi(ST_CollectionExtract(ST_Union(geom), 3))                            AS geom,
           sum(doc_acres) FILTER (WHERE counts)                                          AS acres,
           (ST_Area(ST_Union(geom)::geography) / 4046.8564224)::numeric                  AS map_acres,
           mode() WITHIN GROUP (ORDER BY raw)                                            AS name_on_records,
           string_agg(DISTINCT source, ' + ')                                            AS sources,
           count(DISTINCT doc)                                                           AS document_count,
           string_agg(doc || ' (' || coalesce(extract(year FROM doc_date)::text, '?') || ', ' || round(doc_acres) || ' ac'
                      || CASE WHEN counts THEN '' ELSE ', re-lease' END || ')', ', ' ORDER BY doc) AS documents,
           string_agg(DISTINCT share, '; ')                                              AS mineral_share,
           min(extract(year FROM doc_date))::int                                         AS first_year,
           max(extract(year FROM doc_date))::int                                         AS last_year
      FROM counted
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
       geom,
       round(map_acres)::int                                             AS map_acres
  FROM ranked
 WHERE owner_rank <= 10;

