"""Entity resolution: find links between owners, then build groups (households / families).

Every link is stored in match.candidate with a score, the reasons, the rule (method) and
a status: auto_accepted / needs_review / rejected. Manual decisions in match.override
always win (merge = force a link, split = remove the direct link).

Groups = connected owners over accepted links (computed here with union-find; the
result is the core.owner_group table). group_id = smallest owner_id in the group so it
stays stable across runs as long as that owner stays in the group.

Safe to re-run: candidates are rebuilt each run; overrides are kept.
"""
import json
import sys
from collections import Counter, defaultdict

import dbconn

BUSY_ADDRESS = 12     # more owners than this at one mailing address -> no address-based links
BUSY_CO = 5           # a c/o name used for more owners than this -> review (bank, lawyer, manager)
AUTO = 0.85           # score at or above this is accepted automatically

RULES = f"""
CREATE TEMP TABLE ow ON COMMIT DROP AS
SELECT o.*, count(*) OVER (PARTITION BY address_key) AS addr_n
FROM core.owner o;
CREATE INDEX ON ow (address_key); CREATE INDEX ON ow (name_norm); CREATE INDEX ON ow (last_name);

CREATE TEMP TABLE cand (a bigint, b bigint, link_type text, score numeric, reasons text[], method text) ON COMMIT DROP;

-- R1 same name, same address, small differences (middle initial, punctuation)
INSERT INTO cand
SELECT x.owner_id, y.owner_id, 'same_entity', round(similarity(x.name_norm, y.name_norm)::numeric, 3),
       ARRAY['same mailing address', 'name ' || round(100*similarity(x.name_norm, y.name_norm)) || '% similar'],
       'R1_similar_name_same_address'
FROM ow x JOIN ow y ON y.address_key = x.address_key AND x.owner_id < y.owner_id AND x.owner_type = y.owner_type
WHERE x.addr_n <= {BUSY_ADDRESS}
  AND similarity(x.name_norm, y.name_norm) >= 0.6
  AND (x.owner_type <> 'person' OR (
        x.last_name = y.last_name
        AND (x.first_name = y.first_name OR left(x.first_name,1) = y.first_name OR left(y.first_name,1) = x.first_name)
        AND (x.suffix IS NULL OR y.suffix IS NULL OR x.suffix = y.suffix)
        AND (x.middle_name IS NULL OR y.middle_name IS NULL OR left(x.middle_name,1) = left(y.middle_name,1))));

-- R2 identical name at a different address
INSERT INTO cand
SELECT x.owner_id, y.owner_id, 'same_entity',
       CASE WHEN x.mail_city = y.mail_city THEN 0.92 WHEN x.mail_state = y.mail_state THEN 0.80 ELSE 0.70 END,
       ARRAY['identical name', CASE WHEN x.mail_city = y.mail_city THEN 'same city'
                                    WHEN x.mail_state = y.mail_state THEN 'same state, different city'
                                    ELSE 'different state' END],
       'R2_same_name_other_address'
FROM ow x JOIN ow y ON y.name_norm = x.name_norm AND x.owner_id < y.owner_id AND x.address_key <> y.address_key;

-- R3 household: people at the same mailing address
INSERT INTO cand
SELECT x.owner_id, y.owner_id, 'household',
       CASE WHEN x.last_name = y.last_name THEN 0.90 ELSE 0.60 END,
       ARRAY['same mailing address', CASE WHEN x.last_name = y.last_name THEN 'same last name' ELSE 'different last name' END],
       'R3_household'
FROM ow x JOIN ow y ON y.address_key = x.address_key AND x.owner_id < y.owner_id
WHERE x.owner_type = 'person' AND y.owner_type = 'person' AND x.addr_n <= {BUSY_ADDRESS}
  AND x.address_key NOT LIKE '- |%';

-- R4 co-owners: named on the same parcel (not government / church)
INSERT INTO cand
SELECT DISTINCT least(p.owner_id, q.owner_id), greatest(p.owner_id, q.owner_id), 'co_owner', 0.95,
       ARRAY['named on the same parcel', p.capacity || ' + ' || q.capacity], 'R4_same_parcel'
FROM core.parcel_owner p JOIN core.parcel_owner q ON q.parcel_uid = p.parcel_uid AND p.owner_id < q.owner_id
JOIN core.owner a ON a.owner_id = p.owner_id JOIN core.owner b ON b.owner_id = q.owner_id
WHERE p.active AND q.active AND p.capacity <> 'c_o' AND q.capacity <> 'c_o'
  AND a.owner_type NOT IN ('government','church') AND b.owner_type NOT IN ('government','church');

-- R5 c/o: the c/o name and the owners of that parcel
CREATE TEMP TABLE co_use ON COMMIT DROP AS
SELECT c.owner_id, count(DISTINCT o.owner_id) AS n
FROM core.parcel_owner c JOIN core.parcel_owner o ON o.parcel_uid = c.parcel_uid AND o.capacity <> 'c_o' AND o.active
WHERE c.capacity = 'c_o' AND c.active GROUP BY 1;
INSERT INTO cand
SELECT DISTINCT least(c.owner_id, o.owner_id), greatest(c.owner_id, o.owner_id), 'c_o',
       CASE WHEN u.n > {BUSY_CO} THEN 0.50 ELSE 0.90 END,
       ARRAY['c/o on the same parcel'] || CASE WHEN u.n > {BUSY_CO} THEN ARRAY['c/o used for ' || u.n || ' owners (bank / lawyer / manager?)'] ELSE '{{}}'::text[] END,
       'R5_care_of'
FROM core.parcel_owner c JOIN core.parcel_owner o ON o.parcel_uid = c.parcel_uid AND o.capacity <> 'c_o' AND o.active
JOIN co_use u ON u.owner_id = c.owner_id
WHERE c.capacity = 'c_o' AND c.active AND c.owner_id <> o.owner_id;

-- R6 entity link: a trust / LLC / company name that contains a person's name
CREATE TEMP TABLE etok ON COMMIT DROP AS
SELECT DISTINCT owner_id, tok, address_key FROM ow, regexp_split_to_table(entity_name, '\\s+') tok
WHERE owner_type IN ('trust','llc','corporation','partnership','estate','other') AND length(tok) > 1;
CREATE INDEX ON etok (tok);
INSERT INTO cand
SELECT DISTINCT least(e.owner_id, p.owner_id), greatest(e.owner_id, p.owner_id), 'entity_link',
       CASE WHEN f.owner_id IS NOT NULL AND e.address_key = p.address_key THEN 0.95
            WHEN e.address_key = p.address_key THEN 0.90
            WHEN f.owner_id IS NOT NULL THEN 0.75 END,
       ARRAY_REMOVE(ARRAY[
            CASE WHEN f.owner_id IS NOT NULL THEN 'entity name has first + last name' ELSE 'entity name has last name' END,
            CASE WHEN e.address_key = p.address_key THEN 'same mailing address' END], NULL),
       'R6_entity_name'
FROM etok e
JOIN ow p ON p.owner_type = 'person' AND p.last_name = e.tok
LEFT JOIN etok f ON f.owner_id = e.owner_id AND f.tok = p.first_name
WHERE (e.address_key = p.address_key AND p.addr_n <= {BUSY_ADDRESS}) OR f.owner_id IS NOT NULL;

-- R7 same entity name (noise words removed), e.g. "DOE FAMILY TRUST" vs "DOE TRUST"
INSERT INTO cand
SELECT x.owner_id, y.owner_id, 'same_entity',
       CASE WHEN x.address_key = y.address_key THEN 0.92 ELSE 0.75 END,
       ARRAY['same entity name', CASE WHEN x.address_key = y.address_key THEN 'same mailing address' ELSE 'different address' END],
       'R7_entity_same_name'
FROM ow x JOIN ow y ON y.entity_name = x.entity_name AND x.owner_id < y.owner_id AND y.owner_type = x.owner_type
WHERE x.owner_type NOT IN ('person','government') AND x.name_norm <> y.name_norm
  AND (x.address_key = y.address_key OR array_length(regexp_split_to_array(x.entity_name, '\\s+'), 1) >= 2);
"""

SAVE = f"""
DELETE FROM match.candidate;
INSERT INTO match.candidate (owner_a, owner_b, link_type, score, reasons, method, status, run_id)
SELECT DISTINCT ON (a, b, link_type) a, b, link_type, score, reasons, method,
       CASE WHEN score >= {AUTO} THEN 'auto_accepted' ELSE 'needs_review' END, %(run)s
FROM cand WHERE a <> b
ORDER BY a, b, link_type, score DESC;

-- manual overrides win
UPDATE match.candidate c SET status = 'rejected'
FROM match.override o WHERE o.action = 'split' AND o.owner_a = c.owner_a AND o.owner_b = c.owner_b;
INSERT INTO match.candidate (owner_a, owner_b, link_type, score, reasons, method, status, run_id)
SELECT owner_a, owner_b, link_type, 1, ARRAY['manual merge: ' || coalesce(note,'')], 'manual', 'auto_accepted', %(run)s
FROM match.override WHERE action = 'merge'
ON CONFLICT (owner_a, owner_b, link_type) DO UPDATE SET status = 'auto_accepted', score = 1,
    reasons = EXCLUDED.reasons, method = 'manual';
"""

SCORE = """
-- decision-maker score per owner (v1, simple and explainable); signals kept as JSON
WITH po AS (
    SELECT x.owner_id, count(DISTINCT x.parcel_uid) AS parcels,
           sum(coalesce(p.acres_deeded, p.acres_gis, 0)) AS acres,
           bool_or(x.capacity = 'trustee') AS is_trustee,
           bool_or(x.capacity IN ('owner','co_owner')) AS is_owner,
           bool_or(x.capacity = 'c_o') AS is_co,
           bool_or(x.name_position = 1) AS first_named
    FROM core.parcel_owner x JOIN core.parcel p USING (parcel_uid) WHERE x.active GROUP BY 1),
g AS (
    SELECT m.group_id, m.owner_id, o.owner_type, o.mail_state, po.parcels, po.acres, po.is_trustee,
           po.is_owner, po.is_co, po.first_named,
           sum(po.acres) OVER (PARTITION BY m.group_id) AS g_acres,
           sum(po.parcels) OVER (PARTITION BY m.group_id) AS g_parcels
    FROM core.owner_group_member m JOIN core.owner o USING (owner_id) LEFT JOIN po USING (owner_id)),
s AS (
    SELECT *, round((
          CASE WHEN owner_type = 'person' THEN 0.30 ELSE 0 END
        + CASE WHEN is_trustee THEN 0.20 WHEN is_owner THEN 0.15 WHEN is_co THEN 0.10 ELSE 0 END
        + 0.25 * coalesce(acres / nullif(g_acres, 0), parcels::numeric / nullif(g_parcels, 0), 0)
        + CASE WHEN mail_state = 'NE' THEN 0.10 ELSE 0 END
        + CASE WHEN first_named THEN 0.10 ELSE 0 END)::numeric, 3) AS score
    FROM g),
best AS (
    SELECT DISTINCT ON (group_id) * FROM s ORDER BY group_id, (owner_type = 'person') DESC, score DESC, owner_id)
UPDATE core.owner_group og SET
    decision_maker_owner_id = CASE WHEN b.owner_type = 'person' THEN b.owner_id END,
    decision_maker_score = CASE WHEN b.owner_type = 'person' THEN b.score END,
    score_signals = jsonb_build_object(
        'version', 'v1', 'is_person', b.owner_type = 'person', 'trustee', coalesce(b.is_trustee, false),
        'owner_or_co_owner', coalesce(b.is_owner, false), 'care_of', coalesce(b.is_co, false),
        'share_of_group_acres', round(coalesce(b.acres / nullif(b.g_acres, 0), 0), 3),
        'nebraska_address', b.mail_state = 'NE', 'named_first_on_parcel', coalesce(b.first_named, false)),
    updated_at = now()
FROM best b WHERE b.group_id = og.group_id;
"""


class UF:
    def __init__(self):
        self.p = {}

    def find(self, x):
        self.p.setdefault(x, x)
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[max(ra, rb)] = min(ra, rb)


def main():
    with dbconn.connect("landco_loader") as conn, conn.transaction():
        cur = conn.cursor()
        run = cur.execute("INSERT INTO match.run (params) VALUES (%s) RETURNING run_id",
                          (json.dumps(dict(busy_address=BUSY_ADDRESS, busy_co=BUSY_CO, auto=AUTO)),)).fetchone()[0]
        cur.execute(RULES)
        cur.execute(SAVE.replace("%(run)s", str(int(run))))

        owners = [r[0] for r in cur.execute("SELECT owner_id FROM core.owner")]
        edges = cur.execute("SELECT owner_a, owner_b, link_type FROM match.candidate WHERE status = 'auto_accepted'").fetchall()
        same, grp = UF(), UF()
        for o in owners:
            same.find(o), grp.find(o)
        for a, b, lt in edges:
            grp.union(a, b)
            if lt == "same_entity":
                same.union(a, b)

        cur.execute("CREATE TEMP TABLE gm (owner_id bigint, group_id bigint, canon bigint) ON COMMIT DROP")
        with cur.copy("COPY gm FROM STDIN") as cp:
            for o in owners:
                cp.write_row([o, grp.find(o), same.find(o)])
        cur.execute("""
            UPDATE core.owner o SET canonical_owner_id = gm.canon FROM gm
            WHERE gm.owner_id = o.owner_id AND o.canonical_owner_id IS DISTINCT FROM gm.canon;
            INSERT INTO core.owner_group (group_id) SELECT DISTINCT group_id FROM gm
            ON CONFLICT (group_id) DO NOTHING;
            INSERT INTO core.owner_group_member (owner_id, group_id)
            SELECT owner_id, group_id FROM gm
            ON CONFLICT (owner_id) DO UPDATE SET group_id = EXCLUDED.group_id;
            DELETE FROM core.owner_group g WHERE NOT EXISTS (SELECT 1 FROM gm WHERE gm.group_id = g.group_id);
            UPDATE core.owner_group_member m SET role = r.capacity FROM (
                SELECT DISTINCT ON (owner_id) owner_id, capacity FROM core.parcel_owner WHERE active
                GROUP BY owner_id, capacity ORDER BY owner_id, count(*) DESC) r
            WHERE r.owner_id = m.owner_id;
            UPDATE core.owner_group g SET owner_count = s.owners, parcel_count = s.parcels, total_acres = 0
            FROM (SELECT m.group_id, count(DISTINCT m.owner_id) owners, count(DISTINCT x.parcel_uid) parcels
                  FROM core.owner_group_member m
                  LEFT JOIN core.parcel_owner x ON x.owner_id = m.owner_id AND x.active
                  GROUP BY 1) s WHERE s.group_id = g.group_id;
        """)
        # acres per group without double counting a parcel shared by members
        cur.execute("""
            UPDATE core.owner_group g SET total_acres = s.acres FROM (
                SELECT group_id, sum(coalesce(acres_deeded, acres_gis, 0)) acres FROM (
                    SELECT DISTINCT m.group_id, p.parcel_uid, p.acres_deeded, p.acres_gis
                    FROM core.owner_group_member m
                    JOIN core.parcel_owner x ON x.owner_id = m.owner_id AND x.active
                    JOIN core.parcel p ON p.parcel_uid = x.parcel_uid) d GROUP BY 1) s
            WHERE s.group_id = g.group_id""")
        cur.execute(SCORE)
        cur.execute("""
            UPDATE core.owner_group g SET label = coalesce(
                (SELECT coalesce(o.first_name || ' ' || o.last_name, o.name_norm) FROM core.owner o WHERE o.owner_id = g.decision_maker_owner_id),
                (SELECT o.name_norm FROM core.owner_group_member m JOIN core.owner o USING (owner_id)
                 WHERE m.group_id = g.group_id ORDER BY o.owner_id LIMIT 1))""")

        st = {}
        st["candidates"] = dict(cur.execute("SELECT status, count(*) FROM match.candidate GROUP BY 1").fetchall())
        st["by_rule"] = {f"{m} {s}": n for m, s, n in cur.execute(
            "SELECT method, status, count(*) FROM match.candidate GROUP BY 1, 2 ORDER BY 1, 2")}
        sizes = Counter(cur.execute("SELECT owner_count FROM core.owner_group").fetchall())
        st["groups"] = sum(sizes.values())
        st["group_size_distribution"] = {str(k[0]): v for k, v in sorted(sizes.items())}
        st["owners"] = len(owners)
        st["distinct_people_entities"] = len({same.find(o) for o in owners})
        cur.execute("UPDATE match.run SET finished_at = now(), stats = %s WHERE run_id = %s", (json.dumps(st), run))
        print(json.dumps(st, indent=1))


if __name__ == "__main__":
    sys.exit(main())
