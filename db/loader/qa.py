"""Data quality report (counts only, no owner names printed)."""
import dbconn

CHECKS = {
    "parcels per county (in Excel / in tax roll / both / with shape)": """
        SELECT c.name, count(*) total, count(*) FILTER (WHERE in_gis_export) excel, count(*) FILTER (WHERE in_tax_roll) tax_roll,
               count(*) FILTER (WHERE in_gis_export AND in_tax_roll) both_files, count(*) FILTER (WHERE geom IS NOT NULL) with_shape
        FROM core.parcel JOIN meta.county c USING (county_fips) GROUP BY 1 ORDER BY 1""",
    "tax amount check: same % of value within a district (share within 2% of district median) and ratio to levy": """
        WITH r AS (SELECT county_fips, taxing_district, tax_amount / total_value AS pct
                   FROM core.parcel WHERE tax_amount > 0 AND total_value > 0),
        m AS (SELECT county_fips, taxing_district, percentile_cont(0.5) WITHIN GROUP (ORDER BY pct) med FROM r GROUP BY 1, 2),
        lev AS (SELECT county_fips, district, max(district_levy) levy FROM staging.district_levy GROUP BY 1, 2)
        SELECT c.name, count(*) parcels,
               round(avg((abs(r.pct / m.med - 1) < 0.02)::int)::numeric, 3) share_consistent,
               round(percentile_cont(0.5) WITHIN GROUP (ORDER BY r.pct * 100 / l.levy)::numeric, 3) median_ratio_to_levy
        FROM r JOIN m USING (county_fips, taxing_district) JOIN meta.county c USING (county_fips)
        LEFT JOIN lev l ON l.county_fips = r.county_fips AND l.district = r.taxing_district
        GROUP BY 1""",
    "section/township/range: tax-roll positions vs Excel (share equal)": """
        SELECT c.name, count(*) compared,
               round(avg((t.section = g.section AND t.township = g.township AND t.range = g.range)::int)::numeric, 3) share_equal
        FROM staging.tax_roll t JOIN staging.gis_parcel g USING (county_fips, parcel_id)
        JOIN meta.county c USING (county_fips) WHERE g.section > 0 GROUP BY 1""",
    "owner name 1: tax roll vs Excel (share equal)": """
        SELECT c.name, round(avg((t.owner_name_1 = g.owner_name_1)::int)::numeric, 3)
        FROM staging.tax_roll t JOIN staging.gis_parcel g USING (county_fips, parcel_id)
        JOIN meta.county c USING (county_fips) GROUP BY 1""",
    "possible name-parsing problems (people)": """
        SELECT count(*) FILTER (WHERE first_name IS NULL) no_first_name,
               count(*) FILTER (WHERE array_length(string_to_array(last_name, ' '), 1) > 2) long_last_name,
               count(*) FILTER (WHERE length(first_name) = 1) first_is_initial
        FROM core.owner WHERE owner_type = 'person'""",
    "match candidates by rule and status": """
        SELECT method, status, count(*) FROM match.candidate GROUP BY 1, 2 ORDER BY 1, 2""",
    "biggest groups (owners / parcels / acres / types)": """
        SELECT g.group_id, g.owner_count, g.parcel_count, round(g.total_acres) acres,
               (SELECT string_agg(t || ':' || n, ' ') FROM (SELECT o.owner_type t, count(*) n FROM core.owner_group_member m
                 JOIN core.owner o USING (owner_id) WHERE m.group_id = g.group_id GROUP BY 1 ORDER BY 2 DESC) x) types
        FROM core.owner_group g ORDER BY owner_count DESC LIMIT 8""",
    "groups with a decision maker / without (entity-only groups)": """
        SELECT count(*) FILTER (WHERE decision_maker_owner_id IS NOT NULL), count(*) FILTER (WHERE decision_maker_owner_id IS NULL)
        FROM core.owner_group""",
}


def main():
    with dbconn.connect("landco_readonly") as conn:
        for title, q in CHECKS.items():
            print(f"\n== {title}")
            for r in conn.execute(q):
                print("  ", r)
        try:
            conn.execute("SELECT 1 FROM raw.keith_tax_roll LIMIT 1")
            print("\n!! readonly can read raw (should not)")
        except Exception:
            print("\nreadonly user cannot read raw tables: OK")


if __name__ == "__main__":
    main()
