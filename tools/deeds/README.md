# County deed records (Register of Deeds index + scanned documents)

Collects recorded documents (deeds, mineral deeds, leases, …) from the state deeds website for a list of
township / section searches, keeps the scanned PDFs in the private documents bucket, and loads the index
into the `deeds.*` tables (migration `db/migrations/005_deeds.sql`).

The site only answers US addresses, so the scraper runs on the **admin server** (standard-library Python,
no installs). The loader runs on the laptop through the database tunnel.

```
admin server                                   S3 (private, KMS)                 database
scrape_deeds.py  -> /var/lib/deeds/<county>/   aws s3 sync  -> deeds/<county>/   load_deeds.py -> deeds.*
build_index.py   -> <county>_publish/ (one folder per section) + _index.jsonl
```

| File | What it does |
|---|---|
| `scrape_deeds.py` | Searches, pages through results, opens each document touching a planned section once, downloads the scan for the chosen types. Resumable: saved pages/PDFs are skipped. 1.5–2 s between requests. |
| `build_index.py` | Builds the section-folder layout (hard links) and `_index.jsonl` (searches + documents + file locations). |
| `run_keith.sh` | Scrape + build + sync for the Keith plan, in one go (used with `systemd-run`). |
| `load_deeds.py` | Streams `_index.jsonl` from S3 and upserts `deeds.instrument`, `deeds.legal`, `deeds.party`, `deeds.search_run`, `deeds.search_hit`. |
| `*_plan.json` | The searches (whole township, or single sections where only a few are needed) and the sections to keep. |

## Storage layout
Server working folder `/var/lib/deeds/<county>/` (one copy of each file, used to resume):
```
search/<search>/pNNN.html, result.json    detail/<year>/<instrument>.html, .json    pdf/<year>/<instrument>.pdf    runs/
```
S3 `deeds/<county>/` – the way the website shows documents: **one folder per section, a document is stored in
every section it covers** (team lead decision 16-Dec; duplicates accepted). Built with hard links in
`/var/lib/deeds/<county>_publish/` by `build_index.py`, then synced:
```
1-15-39/2025-01669.pdf          same document also in 5-16-39/, 22-16-39/, 33-16-39/, 3-16-39/, 5-15-38/
no-section/<instrument>.pdf     legal lines without a section (rare)
_detail/<year>/<instrument>.html
_search/<search>/pNNN.html, result.json
_runs/<time>.log
_index.jsonl                    input for load_deeds.py
```
Database: `deeds.legal.pdf_location` = the copy for that land line's section, `deeds.instrument.pdf_locations` =
all copies, `deeds.v_document_file` = one row per document per section folder. Locations are full `s3://` paths.

## Run
Copy the scripts and plan to `/opt/deeds/` on the admin server (SSM), then:
```
systemd-run --unit deeds-run --working-directory /opt/deeds \
    python3 scrape_deeds.py --plan <plan>.json --out /var/lib/deeds/<county>
journalctl -u deeds-run -f                      # progress
python3 build_index.py --out /var/lib/deeds/<county> --publish /var/lib/deeds/<county>_publish \
    --s3-prefix deeds/<county> --bucket <documents bucket>
aws s3 sync /var/lib/deeds/<county>_publish s3://<documents bucket>/deeds/<county> --only-show-errors
```
`systemd-run` keeps it running after the SSM command returns. Options: `--only <label>` (one search),
`--no-pdf`, `--skip-pdf-types TD,DOT,...` (default skips loans, liens, easements), `--delay 2`.

Then on the laptop (tunnel open):
```
uv run --no-project --python 3.12 --with "psycopg[binary]" python tools/deeds/load_deeds.py \
    --county-fips <fips> --s3-prefix deeds/<county>
```

## Checks
- Every search logs `found N, saved N [OK]` – the count must equal the site's "Records Found".
- Some documents have no scan on the site (the request returns the home page every time); they are marked
  `pdf_status: unavailable` and not retried.
- The server role can read/write the bucket but not delete.
