# LandCo database – how to run

Run every command below from this code folder. Client files and `data_check\` sit one level up (`..\`), outside git.

Database: private RDS PostgreSQL 17 + PostGIS (`landco-db`, us-east-2). Passwords are in
AWS Secrets Manager (`landco/db/*` and the RDS-managed master secret) – never in files.

## 1. Sign in and open the tunnel (each session)

```powershell
aws login --region us-east-2 --profile landco
$env:Path += ";C:\Program Files\Amazon\SessionManagerPlugin\bin"
aws ssm start-session --target i-0123456789abcdef0 `
  --document-name AWS-StartPortForwardingSessionToRemoteHost `
  --parameters "host=landco-db.<your-db-id>.us-east-2.rds.amazonaws.com,portNumber=5432,localPortNumber=15432" `
  --profile landco --region us-east-2
```
Leave that window open; the database is now at `127.0.0.1:15432`.

## 2. Schema changes

Numbered SQL files in `db/migrations/`. Never edit an applied file – add a new one.
```powershell
uv run --no-project --python 3.12 --with "psycopg[binary]" python db\loader\migrate.py
```

## 3. Load a county (repeatable – files already loaded are skipped)

```powershell
uv run --no-project --python 3.12 --with "psycopg[binary]" --with openpyxl python db\loader\run_all.py "..\Lincoln files" ..\data_check\parcels_Lincoln_111.geojson
```
File names must follow the county's export names (`<County>_RealTaxesExport_*.txt`,
`<county>_GISExport_Parcel_*.xlsx`, `<county>_GISExport_DistrictData_*.xlsx`,
`parcels_<County>_<fips>.geojson`).

### Counties without county files yet (state parcel layer only)
Load just the state layer file, then build:
```powershell
uv run --no-project --python 3.12 --with "psycopg[binary]" --with openpyxl python db\loader\load_files.py ..\data_check\parcels_McPherson_117.geojson
cd db\loader; uv run --no-project --python 3.12 --with "psycopg[binary]" python build_core.py
```
`build_core.py` creates these parcels from the state layer (shape, legal, section/township/range, acres, assessed
value, class, districts, latest sale) with `in_tax_roll = in_gis_export = false` and no owners.
Section-township-range: taken from the legal description when it names exactly one (state fields have typos and
are empty for most of Hooker), otherwise from the state fields.
When the county's own files arrive, load them with `run_all.py` as above – the same parcels are filled in.
**First check the parcel ID format matches** (state layer Lincoln IDs look like `0000010.00`).
Loaded this way (11-Dec-2026): Lincoln 23,310, McPherson 1,646, Hooker 1,870 parcels.
The state parcel server blocks non-US connections: Hooker was downloaded on the admin server (SSM Run Command),
copied back through a temporary SSM port forward, checked by SHA-256, and the temp copy deleted from the server.

## 4. Load prospect buy outlines (operator shapefiles)

1. Add one line per tier to `db/prospects_manifest.json` (prospect name, tier, path to the `.shp`).
   Optional: `"records": [1]` takes only some shapes of a file (Prospect C Tier Three holds the buy area as
   shape 1 and an old circle as shape 2); `"kind": "lease_boundary"` + `"name"` stores land the operator already holds
   (shown in yellow as "already leased" in the report). Files with 0 shapes are refused.
   The `.shp`, `.shx`, `.dbf` and `.prj` must all be there.
2. Run (tunnel open):
```powershell
uv run --no-project --python 3.12 --with "psycopg[binary]" --with pyshp --with pyproj --with shapely --with numpy python db\loader\load_prospects.py
```
Add `--dry-run` to only read, convert and check the files.
Files already loaded are skipped; a changed file replaces that tier's shape (old batch marked `superseded`).
Shapes are converted to WGS84 with the official NAD27 grid (~2 m accuracy); the script stops if the grid is missing.
Check: `SELECT * FROM gis.v_prospect_summary;` (parcels per tier – 0 until that county's parcels are loaded).

## Files

| File | What it does |
|---|---|
| `loader/dbconn.py` | connection helper (reads passwords from Secrets Manager) |
| `loader/migrate.py` | creates DB users + applies migrations |
| `loader/taxroll_layout.py` | the fixed-width .txt layout (worked out from the data – confirm with county) |
| `loader/load_files.py` | files -> `raw` (untouched) -> `staging` (parsed) |
| `loader/names.py` | owner name / address cleaning (person vs trust / LLC / ..., C/O, trustees) |
| `loader/build_core.py` | `core.parcel`, `core.parcel_building`, `core.owner`, `core.parcel_owner` |
| `loader/match.py` | entity resolution -> `match.candidate`, groups, decision-maker score |
| `loader/qa.py` | quality report (counts only) |
| `loader/run_all.py` | all of the above in one go |
| `loader/load_prospects.py` | prospect / leased-area shapefiles -> `raw.prospect_shape` -> `gis.area_of_interest` (by name) |
| `prospects_manifest.json` | which shapefile is which prospect / tier |
| `loader/build_prospect_report.py` | Excel: parcels inside each prospect / tier (summary + parcel list with details, well counts/use from `data_check/wells_<County>.geojson`; owner columns appear only once county owners are loaded; leased land in yellow + "Already leased" sheet). Needs `--with shapely` |

## Manual fixes to matching

```sql
-- two owners are the same family / should be grouped
INSERT INTO match.override (owner_a, owner_b, action, note) VALUES (101, 205, 'merge', 'confirmed by phone');
-- a wrong link (owner_a must be the smaller id)
INSERT INTO match.override (owner_a, owner_b, action, note) VALUES (101, 300, 'split', 'different people');
```
Then run `match.py` again. Uncertain links waiting for a decision: `SELECT * FROM match.v_review;`
