# Feature diagrams

1. [Data layers – from raw file to clean record](#1-data-layers)
2. [Load once, never twice](#2-load-once-never-twice)
3. [Owner matching – who is really the same family or entity](#3-owner-matching)
4. [Decision maker – who to call first](#4-decision-maker)
5. [Prospect tiers – which parcels count](#5-prospect-tiers)
6. [Data model (main tables)](#6-data-model)
7. [Security and access](#7-security-and-access)

---

## 1. Data layers

Every number in a report can be traced back to the original line of the original file.

```mermaid
flowchart LR
    F[/County file<br/>or shapefile/] --> META
    subgraph META[meta]
        B[load_batch<br/>file · SHA-256 · status]
    end
    META --> RAW
    subgraph RAW[raw – exactly as received]
        R1[one table per county<br/>and file type]
    end
    RAW --> STG
    subgraph STG[staging – parsed]
        S1[typed columns<br/>numbers · dates · acres]
    end
    STG --> CORE
    subgraph CORE[core – one clean record]
        C1[parcel] --- C2[parcel_owner] --- C3[owner]
        C3 --- C4[owner_group]
    end
    CORE --> MATCH[match<br/>owner links + review]
    CORE --> GIS[gis<br/>prospect areas · leased land]
    CORE --> CRM[crm<br/>CRM sync – planned]
    GIS --> REP[[Excel reports]]
    CORE --> REP
```

| Layer | Purpose | Changed by |
|---|---|---|
| `meta` | Which file was loaded, when, by whom, with what result | every loader |
| `raw` | The file exactly as received (audit trail) | `load_files.py`, `load_prospects.py` |
| `staging` | The same rows with proper types | `load_files.py` |
| `core` | One record per parcel and per owner, with links | `build_core.py` |
| `match` | Possible "same person" links with a score and the reasons | `match.py` |
| `gis` | Prospect buy outlines (tiers) and already-leased land | `load_prospects.py` |
| `crm` | Links to the CRM (planned) | – |

---

## 2. Load once, never twice

```mermaid
flowchart TD
    A[New file in folder] --> B{Known file name<br/>pattern?}
    B -- no --> X[Skip and say so]
    B -- yes --> C[SHA-256 fingerprint]
    C --> D{Fingerprint in<br/>meta.load_batch?}
    D -- yes --> Y[Skip: already loaded]
    D -- no --> E[Begin transaction]
    E --> F[raw: every line as is]
    F --> G[staging: parse + type]
    G --> H{Any error?}
    H -- yes --> R[Roll back: nothing saved]
    H -- no --> K[status = parsed · commit]
    K --> L[build_core picks the<br/>latest parsed batch]
```

A corrected file from the county gets a new fingerprint, so it loads as a new batch. The core tables are then rebuilt from the newest batch.

---

## 3. Owner matching

The tax roll lists names, not people. One family can appear as a person, a spouse, a trust and an LLC.
Seven explainable rules propose links. Every link is stored with its **score and reasons**.

```mermaid
flowchart LR
    O[(core.owner<br/>+ parcel_owner)] --> R1 & R2 & R3 & R4 & R5 & R6 & R7
    R1[R1 similar name,<br/>same address]
    R2[R2 identical name,<br/>other address]
    R3[R3 household:<br/>same mailing address]
    R4[R4 co-owners on<br/>the same parcel]
    R5[R5 c/o name and<br/>the parcel owners]
    R6[R6 trust / LLC name<br/>contains a person]
    R7[R7 same entity name<br/>noise words removed]
    R1 & R2 & R3 & R4 & R5 & R6 & R7 --> S{score}
    S -- "≥ 0.85" --> AA[auto accepted]
    S -- "< 0.85" --> NR[needs review]
    OV[/manual decisions<br/>merge · split/] -->|always win| AA
    OV -->|split| RJ[rejected]
    AA --> UF[union-find:<br/>connected owners]
    UF --> G[(owner_group<br/>one row per family / entity)]
```

Built-in safeguards:
- A **busy mailing address** (more than 12 owners, e.g. a bank or law office) does not link people as a household.
- A **busy c/o name** (on more than 5 parcels, e.g. a management company) gets a low score that needs review.
- Government and church owners are never linked as co-owners.

---

## 4. Decision maker

Within each owner group, each person gets a simple, explainable score. The reasons are saved as JSON next to the result.

```mermaid
flowchart LR
    P[Person in the group] --> S1[+0.30 is a person]
    P --> S2[+0.20 trustee<br/>or +0.15 owner<br/>or +0.10 c/o]
    P --> S3[+0.25 × share of the<br/>group's acres]
    P --> S4[+0.10 lives in-state]
    P --> S5[+0.10 named first<br/>on the deed line]
    S1 & S2 & S3 & S4 & S5 --> T[score 0 – 0.95]
    T --> D[Highest score =<br/>decision maker]
    D --> J[(score_signals JSON:<br/>why this person)]
```

Groups made only of companies or agencies get no decision maker.

---

## 5. Prospect tiers

The operator sends each prospect as nested buy outlines (Tier 1 inside Tier 2 inside Tier 3), plus outlines of land already leased.
The report decides for each parcel how it relates to each outline:

```mermaid
flowchart TD
    P[Parcel touches a<br/>tier outline] --> A[acres inside = area of<br/>parcel ∩ outline]
    A --> N{under 0.5 ac AND<br/>under 10 % of parcel?}
    N -- yes --> DROP[Map-edge sliver:<br/>left out]
    N -- no --> C{at least 10 ac OR<br/>10 % of parcel inside?}
    C -- yes --> IN[Counts in this tier]
    C -- no --> EDGE[Edge parcel:<br/>listed, not counted]
    IN --> T[Innermost tier wins:<br/>1 › 2 › 3]
    T --> L{inside an<br/>already-leased outline?}
    EDGE --> L
    L -- yes --> Y[Marked yellow:<br/>already leased]
    L -- no --> OK[Open to approach]
```

| Colour in the report | Meaning |
|---|---|
| Green | Tier 1 |
| Light blue | Tier 2 |
| Orange | Tier 3 |
| Grey | Edge only (touches the outline but not counted) |
| Yellow | Already leased |

Each parcel row also shows: acres inside each tier, assessed value and $/acre, last sale, deed reference,
active wells and irrigated acres from the state well registry, and other parcels on the same deed.

---

## 6. Data model

Main tables only. Staging and raw tables mirror the county files.

```mermaid
erDiagram
    COUNTY ||--o{ LOAD_BATCH : "files from"
    COUNTY ||--o{ PARCEL : has
    LOAD_BATCH ||--o{ PARCEL : "first / last seen in"
    PARCEL ||--o{ PARCEL_BUILDING : has
    PARCEL ||--o{ PARCEL_OWNER : "owned via"
    OWNER ||--o{ PARCEL_OWNER : "owns via"
    OWNER ||--|| OWNER_GROUP_MEMBER : "belongs to"
    OWNER_GROUP ||--o{ OWNER_GROUP_MEMBER : contains
    OWNER_GROUP |o--o| OWNER : "decision maker"
    OWNER ||--o{ MATCH_CANDIDATE : "linked as a / b"
    OWNER ||--o{ MATCH_OVERRIDE : "manual decision"
    OWNER ||--o{ SKIP_TRACE_RESULT : traced
    LOAD_BATCH ||--o{ AREA_OF_INTEREST : "loaded in"

    COUNTY {
        char3 county_fips PK
        text name
        char2 state
    }
    LOAD_BATCH {
        bigint batch_id PK
        text source_kind
        text file_sha256 UK
        text status
        timestamptz loaded_at
    }
    PARCEL {
        bigint parcel_uid PK
        char3 county_fips FK
        text parcel_id
        text legal_description
        text plss_key "T-R-S, generated"
        numeric acres_deeded
        numeric total_value
        date last_sale_date
        text deed_book
        geometry geom "MultiPolygon 4326"
    }
    PARCEL_BUILDING {
        bigint parcel_uid FK
        text appraisal_id
        smallint year_built
    }
    OWNER {
        bigint owner_id PK
        text owner_type "person, trust, llc ..."
        text name_norm
        text entity_name
        text address_key
        bigint canonical_owner_id
    }
    PARCEL_OWNER {
        bigint parcel_uid FK
        bigint owner_id FK
        text capacity "owner, co_owner, trustee, c_o ..."
        text source
        boolean active
    }
    OWNER_GROUP {
        bigint group_id PK "smallest owner_id"
        int owner_count
        int parcel_count
        numeric total_acres
        bigint decision_maker_owner_id FK
        numeric decision_maker_score
        jsonb score_signals
    }
    OWNER_GROUP_MEMBER {
        bigint owner_id PK
        bigint group_id FK
        text role
    }
    MATCH_CANDIDATE {
        bigint owner_a FK
        bigint owner_b FK
        text link_type
        numeric score
        text_array reasons
        text status "auto_accepted, needs_review, rejected"
    }
    MATCH_OVERRIDE {
        bigint owner_a FK
        bigint owner_b FK
        text action "merge, split"
        text note
    }
    SKIP_TRACE_RESULT {
        bigint result_id PK
        bigint owner_id FK
        text vendor
        smallint age
        jsonb raw
    }
    AREA_OF_INTEREST {
        bigint aoi_id PK
        text name UK
        text kind "prospect, lease_boundary"
        text prospect
        smallint tier
        numeric acres
        geometry geom
    }
```

---

## 7. Security and access

```mermaid
flowchart LR
    subgraph Roles[Database roles · one secret each]
        OW[owner<br/>creates tables<br/>migrations only]
        LD[loader<br/>reads + writes data<br/>scripts]
        RO[readonly<br/>reads core / gis / views<br/>no raw files]
    end
    SM[(Secrets Manager)] --> OW & LD & RO
    U[Analyst] -->|AWS sign-in| SSM[Session Manager tunnel]
    SSM --> DB[(Private RDS<br/>encrypted · TLS)]
    OW & LD & RO --> DB
    DB -. no public IP .- NET((Internet))
```

- No passwords in code or files. Scripts fetch them from Secrets Manager at run time.
- The database has no public address. The only way in is the audited Session Manager tunnel.
- The read-only role cannot see the raw county files, only the cleaned tables and views.
