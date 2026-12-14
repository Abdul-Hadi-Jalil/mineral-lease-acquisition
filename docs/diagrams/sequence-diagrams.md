# Sequence diagrams – what each script does and what it returns

All scripts live in [db/loader](../../db/loader). They talk to the database through
`dbconn.connect(role)`. That call reads the role's password from Secrets Manager and connects to the local tunnel port.

1. [Secure connection](#1-secure-connection)
2. [Loading county files](#2-loading-county-files--load_filespy)
3. [Full rebuild pipeline](#3-full-rebuild-pipeline--run_allpy)
4. [Owner matching](#4-owner-matching--matchpy)
5. [Loading prospect maps](#5-loading-prospect-maps--load_prospectspy)
6. [Prospect parcel report](#6-prospect-parcel-report--build_prospect_reportpy)
7. [Schema migrations](#7-schema-migrations--migratepy)
8. [Public showcase sync](#8-public-showcase-sync)

---

## 1. Secure connection

`open_tunnel.bat` keeps a port-forward open. Every script then connects to a local port as if the database were local.

```mermaid
sequenceDiagram
    autonumber
    actor A as Analyst
    participant T as open_tunnel.bat
    participant CLI as AWS CLI
    participant SSM as Session Manager
    participant EC2 as Admin host (EC2)
    participant PY as Python script
    participant SM as Secrets Manager
    participant DB as RDS PostgreSQL

    A->>T: double-click (keep window open)
    T->>CLI: sts get-caller-identity
    alt session expired
        CLI-->>T: error
        T->>CLI: aws login (browser sign-in)
        CLI-->>A: sign-in link
        A-->>CLI: approves in browser
    end
    T->>SSM: start-session (PortForwardingToRemoteHost)
    SSM->>EC2: open channel (agent, outbound only)
    EC2->>DB: TCP 5432 inside the VPC
    SSM-->>T: listening on 127.0.0.1 (local port)

    A->>PY: run a script
    PY->>SM: get-secret-value (role secret)
    SM-->>PY: username + password (cached for the run)
    PY->>DB: connect via tunnel, sslmode=require
    DB-->>PY: session
    Note over T,DB: The tunnel closes after ~20 min idle – run the .bat again
```

---

## 2. Loading county files – `load_files.py`

Each file is loaded exactly once. A re-run with the same file does nothing.

```mermaid
sequenceDiagram
    autonumber
    actor A as Analyst
    participant LF as load_files.py
    participant FS as County folder
    participant MB as meta.load_batch
    participant RAW as raw county tables
    participant ST as staging.*

    A->>LF: python load_files.py folder
    LF->>FS: list files
    loop every file
        LF->>LF: classify(name) → (county, kind)
        alt unknown file type
            LF-->>A: "skip (not a known file type)"
        else known
            LF->>LF: SHA-256 of the file
            LF->>MB: is this hash already loaded?
            alt already loaded
                MB-->>LF: yes
                LF-->>A: "already loaded, skipped"
            else new file
                Note over LF,ST: one transaction per file
                LF->>MB: INSERT batch (status = loading)
                MB-->>LF: batch_id
                LF->>RAW: insert every line / row unchanged
                LF->>ST: parse into typed columns (numbers, dates, acres, owners)
                LF->>MB: status = parsed, row_count
                LF-->>A: "loaded: file → batch N, M rows"
            end
        end
    end
```

**Returns:** one line per file (loaded / skipped). On error the file's transaction rolls back, so the database never holds half a file.

---

## 3. Full rebuild pipeline – `run_all.py`

```mermaid
sequenceDiagram
    autonumber
    actor A as Analyst
    participant RA as run_all.py
    participant LF as load_files
    participant BC as build_core
    participant MA as match
    participant QA as qa
    participant DB as Database

    A->>RA: python run_all.py folder
    RA->>LF: main(folder)
    LF->>DB: new files → raw + staging
    LF-->>RA: done
    RA->>BC: main()
    BC->>DB: latest parsed batch per county & kind
    BC->>DB: upsert core.parcel (county Excel + tax roll + state shape)
    BC->>DB: upsert core.parcel_building, core.owner, core.parcel_owner
    BC->>DB: fill section / township / range from the legal description
    BC-->>RA: counts (parcels, shapes, owners, links)
    RA->>MA: main()
    MA->>DB: candidate links → owner groups → decision maker
    MA-->>RA: links by rule, groups, review queue size
    RA->>QA: main()
    QA->>DB: data-quality checks (counts only)
    QA-->>A: report – no owner names printed
```

---

## 4. Owner matching – `match.py`

```mermaid
sequenceDiagram
    autonumber
    participant MA as match.py
    participant RUN as match.run
    participant OW as core.owner / parcel_owner
    participant CAN as match.candidate
    participant OV as match.override
    participant GR as core.owner_group

    MA->>RUN: start run (params)
    RUN-->>MA: run_id
    loop rules R1 … R7
        MA->>OW: find owner pairs for the rule (SQL)
        OW-->>MA: pairs + score + reasons → temp table
    end
    MA->>CAN: replace all links: best score per pair and link type
    Note over MA,CAN: score 0.85 or more → auto_accepted, else needs_review
    MA->>OV: manual decisions (always win)
    OV-->>CAN: split → rejected · merge → accepted (score 1)
    MA->>MA: union-find over accepted links
    MA->>GR: write groups (group_id = smallest owner_id) and members
    MA->>GR: score each person → decision maker + reasons (JSON)
    MA->>RUN: finish run (stats)
    MA-->>MA: print links per rule, group count, review count
```

---

## 5. Loading prospect maps – `load_prospects.py`

The manifest file lists each shapefile with its prospect, tier and kind (`prospect` or `lease_boundary`).
If a file holds several shapes, the manifest can also pick which ones to load.

```mermaid
sequenceDiagram
    autonumber
    actor A as Analyst
    participant LP as load_prospects.py
    participant MF as prospects_manifest.json
    participant SHP as Shapefile (.shp/.dbf/.prj)
    participant PJ as pyproj (NADCON grids)
    participant MB as meta.load_batch
    participant RAW as raw.prospect_shape
    participant AOI as gis.area_of_interest

    A->>LP: python load_prospects.py [--dry-run]
    LP->>MF: read entries
    loop every entry
        LP->>SHP: read shapes (+ chosen record numbers)
        alt file has no shapes / bad record number
            LP-->>A: STOP with a clear message
        end
        LP->>PJ: source CRS → WGS84 (best available transform)
        PJ-->>LP: lat/long geometry + accuracy
        LP->>LP: valid MultiPolygon, acres in an equal-area CRS
        LP->>LP: fingerprint = SHA-256(files [+ chosen shapes])
        LP-->>A: name, kind, acres, bounds, transform used
        alt --dry-run
            LP-->>A: "dry-run" (no database connection at all)
        else real load
            LP->>MB: fingerprint already loaded?
            alt same fingerprint
                LP-->>A: "skipped"
            else new or changed
                LP->>MB: INSERT batch
                LP->>RAW: original shapes + attributes
                LP->>AOI: upsert by name (kind, prospect, tier, acres, geom)
                LP->>MB: old batch → superseded (if replaced)
                LP-->>A: "loaded"
            end
        end
    end
```

---

## 6. Prospect parcel report – `build_prospect_report.py`

```mermaid
sequenceDiagram
    autonumber
    actor A as Analyst
    participant RP as build_prospect_report.py
    participant DB as Database (views)
    participant W as Well registry files
    participant XL as Excel workbook

    A->>RP: python build_prospect_report.py report.xlsx
    RP->>DB: parcels touching each prospect tier (+ acres inside each tier)
    DB-->>RP: rows: parcel, tier, acres inside, value, sale, deed, owners
    RP->>DB: leased-land outlines and parcels inside them
    DB-->>RP: leased parcels
    RP->>W: load wells → spatial index (STRtree)
    loop every parcel
        RP->>RP: drop slivers (under 0.5 ac and under 10 % of parcel)
        RP->>RP: counts in a tier if ≥ 10 ac or ≥ 10 % inside, else "edge"
        RP->>RP: innermost tier, already-leased flag
        RP->>RP: wells inside the parcel / tier part → use + irrigated acres
        RP->>RP: same deed book/page → "parcels on the same deed"
    end
    RP->>XL: Summary (KPIs per prospect & tier, leased block)
    RP->>XL: Parcels (one row per parcel, tier colours)
    RP->>XL: Largest parcels · Already leased
    RP-->>A: file path + row counts
```

---

## 7. Schema migrations – `migrate.py`

```mermaid
sequenceDiagram
    autonumber
    actor A as Analyst
    participant MG as migrate.py
    participant SM as Secrets Manager
    participant DB as Database
    participant SMG as public.schema_migration

    A->>MG: python migrate.py
    MG->>SM: master secret
    MG->>DB: ensure roles (owner, loader, readonly)
    MG->>SM: create role secrets if missing (random passwords)
    loop migrations/NNN_*.sql in order
        MG->>SMG: applied before?
        alt applied and checksum same
            MG-->>A: skip
        else applied but file changed
            MG-->>A: STOP – never edit an applied migration
        else new
            MG->>DB: run file in one transaction (001 as master, rest as owner)
            MG->>SMG: record name + checksum
        end
    end
```

---

## 8. Public showcase sync

The working repository is private. Each commit there runs a git hook that publishes a cleaned copy.

```mermaid
sequenceDiagram
    autonumber
    actor D as Developer
    participant WR as Private working repo
    participant HK as post-commit hook
    participant SY as sync_public.py
    participant PC as Public copy (local)
    participant GH as GitHub (public)

    D->>WR: git commit
    WR->>HK: run hook
    HK->>SY: --push
    SY->>WR: git ls-files (tracked files only)
    SY->>SY: skip private files, replace sensitive words
    SY->>SY: leak check (forbidden word list)
    alt a forbidden word is found
        SY-->>D: STOP – nothing is pushed
    else clean
        SY->>PC: mirror files
        SY->>PC: git commit
        SY->>GH: git push
        SY-->>D: "pushed"
    end
```
