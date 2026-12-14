# Mineral Lease Acquisition – landowner data platform

Private GIS database that maps landowners inside oil prospect areas, groups them into families with a
decision maker, and feeds them to the CRM for lease outreach.

> Showcase copy of a real client project. Client, operator, prospect names and cloud identifiers have been
> replaced (e.g. `landco`, `PROSPECT A`, `123456789012`). No client data is included – only code.

![Architecture](docs/diagrams/architecture.png)

More diagrams in [docs/diagrams](docs/diagrams/README.md): [script sequence diagrams](docs/diagrams/sequence-diagrams.md)
and [feature diagrams](docs/diagrams/feature-diagrams.md) (data layers, owner matching, prospect tiers, data model).

## What it does

1. **Loads county records** – fixed-width tax rolls (layout reverse-engineered, none was provided), parcel and
   district exports – into `raw` tables exactly as received. Every file is fingerprinted (SHA-256), so the same
   file is never loaded twice.
2. **Cleans and links** – parcels, buildings, owners and parcel↔owner links; splits owner strings into people,
   trusts, LLCs, companies, trustees and C/O contacts.
3. **Matches owners who belong together** (families, households, a person and their trust/LLC) with a score and
   the reasons for every link, a review queue, and manual merge/split overrides that always win.
4. **Picks a decision maker** per owner group (scored, with reasons stored).
5. **Maps it** – PostGIS parcel shapes from the state parcel layer, prospect outlines from the operator's
   shapefiles (NAD27 → WGS84 with the NADCON grid), filters by prospect tier or section/township/range.
6. **Reports** – per-tier parcel counts, acres inside, value, land use, wells, how few parcels hold most of the
   land, and already-leased land highlighted.
7. **CRM / map ready** – views for Felt maps and tables for the Close CRM sync and skip tracing.

## Stack

| Part | Technology |
|---|---|
| Database | Amazon RDS PostgreSQL 17 + PostGIS 3.5, pg_trgm, fuzzystrmatch, unaccent |
| Access | Private subnets only; AWS Systems Manager port-forwarding tunnel (no public endpoint) |
| Secrets | AWS Secrets Manager + KMS; nothing in code |
| Infrastructure | CloudFormation (`infra/foundation.yaml`): VPC, private RDS, SSM admin host |
| Loaders | Python 3.12 – psycopg, pyshp, pyproj, shapely, openpyxl |

## Layout

```
db/migrations/   numbered SQL migrations (schemas, tables, views, prospects); applied once, checksummed
db/loader/       loaders, owner matching, report builders, DB connection helper
db/README.md     how to run (tunnel, migrations, loads, reports)
infra/           AWS CloudFormation template
```

Database layers: `meta` (load log) → `raw` (as received) → `staging` (typed) → `core` (clean parcels, owners,
groups) + `match` (owner links), `gis` (prospects, map views), `crm` (CRM sync).

## Running it

See [db/README.md](db/README.md). Prospect outlines are listed in `db/prospects_manifest.json` – an example is in
[db/prospects_manifest.example.json](db/prospects_manifest.example.json).
