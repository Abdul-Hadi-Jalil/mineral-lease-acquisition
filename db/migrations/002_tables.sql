-- 002: all tables (runs as landco_owner). Layers: meta -> raw -> staging -> core,
-- plus match (entity resolution), crm (Close), gis (areas, Felt views).

------------------------------------------------------------------ meta
CREATE TABLE meta.county (
    county_fips char(3) PRIMARY KEY,
    name        text NOT NULL UNIQUE,          -- lower case, used in raw table names
    state       char(2) NOT NULL DEFAULT 'NE'
);
INSERT INTO meta.county VALUES
    ('005','arthur','NE'), ('101','keith','NE'), ('111','lincoln','NE'),
    ('117','mcpherson','NE'), ('135','perkins','NE');

CREATE TABLE meta.load_batch (
    batch_id     bigserial PRIMARY KEY,
    county_fips  char(3) NOT NULL REFERENCES meta.county,
    source_kind  text NOT NULL CHECK (source_kind IN ('tax_roll','gis_parcel','district','parcel_shape')),
    file_name    text NOT NULL,
    file_sha256  text NOT NULL UNIQUE,         -- same file twice = skipped (idempotent)
    file_bytes   bigint,
    row_count    integer,
    status       text NOT NULL DEFAULT 'loading'
                 CHECK (status IN ('loading','loaded','parsed','failed','superseded')),
    loaded_at    timestamptz NOT NULL DEFAULT now(),
    loaded_by    text NOT NULL DEFAULT current_user,
    notes        text
);

-- Raw tables are one per county (the client's design). This creates them for a county;
-- runs as the owner so the loader can call it for a new county without DDL rights.
CREATE FUNCTION meta.ensure_county_raw(p_county text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM meta.county WHERE name = p_county) THEN
        RAISE EXCEPTION 'unknown county %', p_county;
    END IF;
    EXECUTE format($f$CREATE TABLE IF NOT EXISTS raw.%I (
        batch_id bigint NOT NULL REFERENCES meta.load_batch ON DELETE CASCADE,
        line_no  integer NOT NULL,
        line     text NOT NULL,                -- untouched fixed-width line (506 chars)
        PRIMARY KEY (batch_id, line_no))$f$, p_county || '_tax_roll');
    EXECUTE format($f$CREATE TABLE IF NOT EXISTS raw.%I (
        batch_id bigint NOT NULL REFERENCES meta.load_batch ON DELETE CASCADE,
        row_no   integer NOT NULL,
        record   jsonb NOT NULL,               -- every Excel column, untouched
        PRIMARY KEY (batch_id, row_no))$f$, p_county || '_gis_parcel');
    EXECUTE format($f$CREATE TABLE IF NOT EXISTS raw.%I (
        batch_id bigint NOT NULL REFERENCES meta.load_batch ON DELETE CASCADE,
        row_no   integer NOT NULL,
        record   jsonb NOT NULL,
        PRIMARY KEY (batch_id, row_no))$f$, p_county || '_district');
    EXECUTE format($f$CREATE TABLE IF NOT EXISTS raw.%I (
        batch_id bigint NOT NULL REFERENCES meta.load_batch ON DELETE CASCADE,
        row_no   integer NOT NULL,
        feature  jsonb NOT NULL,               -- GeoJSON feature from the state parcel layer
        PRIMARY KEY (batch_id, row_no))$f$, p_county || '_parcel_shape');
END $$;
REVOKE ALL ON FUNCTION meta.ensure_county_raw(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION meta.ensure_county_raw(text) TO landco_loader;

------------------------------------------------------------------ staging
CREATE TABLE staging.tax_roll (
    batch_id        bigint NOT NULL REFERENCES meta.load_batch ON DELETE CASCADE,
    line_no         integer NOT NULL,
    county_fips     char(3) NOT NULL,
    tax_year        smallint,
    statement_no    text,
    parcel_id       text NOT NULL,
    other_id        text,                       -- chars 20-28, meaning not confirmed
    owner_name_1    text,
    owner_name_2    text,
    mail_addr_1     text,
    mail_addr_2     text,
    mail_city_state_zip text,
    mail_city       text,
    mail_state      text,
    mail_zip        text,
    legal_description text,
    situs           text,
    section         smallint,
    township        smallint,
    range           smallint,
    tax_amount      numeric(12,2),              -- chars 417-425, cents -> dollars
    extra           jsonb,                      -- the other amount/flag blocks, unlabelled
    PRIMARY KEY (batch_id, line_no)
);
CREATE INDEX ON staging.tax_roll (county_fips, parcel_id);

CREATE TABLE staging.gis_parcel (
    batch_id        bigint NOT NULL REFERENCES meta.load_batch ON DELETE CASCADE,
    row_no          integer NOT NULL,
    county_fips     char(3) NOT NULL,
    parcel_id       text NOT NULL,
    geo_location    text,
    situs_address   text,
    situs_city      text,
    owner_name_1    text,
    owner_name_2    text,
    mail_addr_1     text,
    mail_addr_2     text,
    mail_city       text,
    mail_state      text,
    mail_zip        text,
    legal_description text,
    section         smallint,
    township        smallint,
    range           smallint,
    range_dir       text,
    acres           numeric(12,3),
    irrigation_type text,
    total_value     numeric(14,2),
    land_value      numeric(14,2),
    agland_value    numeric(14,2),
    building_value  numeric(14,2),
    other_value     numeric(14,2),
    property_class  text,
    taxing_district text,
    district_description text,
    school_district text,
    deed_book       text,
    deed_page       text,
    sale_date       date,
    sale_amount     numeric(14,2),
    last_update     date,
    record          jsonb,                      -- all columns, for anything not typed above
    PRIMARY KEY (batch_id, row_no)
);
CREATE INDEX ON staging.gis_parcel (county_fips, parcel_id);

CREATE TABLE staging.district_levy (
    batch_id        bigint NOT NULL REFERENCES meta.load_batch ON DELETE CASCADE,
    row_no          integer NOT NULL,
    county_fips     char(3) NOT NULL,
    tax_year        smallint,
    district        text,
    district_description text,
    district_levy   numeric(12,8),
    authority       text,
    authority_description text,
    authority_levy  numeric(12,8),
    fund            text,
    fund_description text,
    fund_levy       numeric(12,8),
    PRIMARY KEY (batch_id, row_no)
);

CREATE TABLE staging.parcel_shape (
    batch_id        bigint NOT NULL REFERENCES meta.load_batch ON DELETE CASCADE,
    row_no          integer NOT NULL,
    county_fips     char(3) NOT NULL,
    parcel_id       text,
    state_pid       text,
    acres_gis       numeric(12,3),
    geom            geometry(MultiPolygon, 4326),
    PRIMARY KEY (batch_id, row_no)
);
CREATE INDEX ON staging.parcel_shape (county_fips, parcel_id);

------------------------------------------------------------------ core
CREATE TABLE core.parcel (
    parcel_uid      bigserial PRIMARY KEY,
    county_fips     char(3) NOT NULL REFERENCES meta.county,
    parcel_id       text NOT NULL,
    state_pid       text,
    geo_location    text,
    situs_address   text,
    situs_city      text,
    legal_description text,
    section         smallint,
    township        smallint,
    range           smallint,
    range_dir       text,
    plss_key        text GENERATED ALWAYS AS (
                        CASE WHEN township > 0 AND range > 0 AND section > 0
                        THEN 'T' || lpad(township::text,3,'0') || 'N-R' || lpad(range::text,2,'0')
                             || coalesce(range_dir,'W') || '-S' || lpad(section::text,2,'0') END) STORED,
    acres_deeded    numeric(12,3),
    acres_gis       numeric(12,3),
    irrigation_type text,
    property_class  text,
    total_value     numeric(14,2),
    taxing_district text,
    school_district text,
    tax_year        smallint,
    tax_amount      numeric(12,2),
    deed_book       text,
    deed_page       text,
    last_sale_date  date,
    last_sale_amount numeric(14,2),
    in_tax_roll     boolean NOT NULL DEFAULT false,
    in_gis_export   boolean NOT NULL DEFAULT false,
    status          text NOT NULL DEFAULT 'new',   -- for Felt colours / workflow
    geom            geometry(MultiPolygon, 4326),
    first_batch_id  bigint REFERENCES meta.load_batch,
    last_batch_id   bigint REFERENCES meta.load_batch,
    updated_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (county_fips, parcel_id)
);
CREATE INDEX parcel_geom_gix ON core.parcel USING gist (geom);
CREATE INDEX ON core.parcel (township, range, section);

-- The parcel Excel export repeats a parcel once per building; buildings live here.
CREATE TABLE core.parcel_building (
    parcel_uid      bigint NOT NULL REFERENCES core.parcel ON DELETE CASCADE,
    appraisal_id    text NOT NULL,
    year_built      smallint,
    floor_area      numeric(12,2),
    building_cost_new numeric(14,2),
    style_1         text,
    style_2         text,
    condition       text,
    quality         text,
    PRIMARY KEY (parcel_uid, appraisal_id)
);

CREATE TABLE core.owner (
    owner_id        bigserial PRIMARY KEY,
    owner_type      text NOT NULL DEFAULT 'unknown' CHECK (owner_type IN
                    ('person','trust','llc','corporation','partnership','estate',
                     'government','church','other','unknown')),
    name_raw        text NOT NULL,
    name_norm       text NOT NULL,              -- upper, no punctuation, "LAST FIRST M" for people
    first_name      text,
    middle_name     text,
    last_name       text,
    suffix          text,
    entity_name     text,                       -- trust / company name without the noise words
    mail_addr_1     text,
    mail_addr_2     text,
    mail_city       text,
    mail_state      text,
    mail_zip5       text,
    address_key     text,                       -- normalized mailing address, used for matching
    canonical_owner_id bigint,                  -- set by entity resolution (same real person/entity)
    created_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (name_norm, address_key)
);
CREATE INDEX owner_name_trgm ON core.owner USING gin (name_norm gin_trgm_ops);
CREATE INDEX owner_entity_trgm ON core.owner USING gin (entity_name gin_trgm_ops);
CREATE INDEX ON core.owner (address_key);
CREATE INDEX ON core.owner (last_name);

CREATE TABLE core.parcel_owner (               -- the edge table
    parcel_uid      bigint NOT NULL REFERENCES core.parcel ON DELETE CASCADE,
    owner_id        bigint NOT NULL REFERENCES core.owner ON DELETE CASCADE,
    capacity        text NOT NULL CHECK (capacity IN
                    ('owner','co_owner','trustee','c_o','member','life_estate','other')),
    ownership_share numeric(9,6),               -- unknown from the tax roll; filled from title
    source          text NOT NULL CHECK (source IN ('tax_roll','gis_export','title','manual')),
    name_position   smallint,                   -- 1 = first name line, 2 = second
    active          boolean NOT NULL DEFAULT true,
    first_batch_id  bigint REFERENCES meta.load_batch,
    last_batch_id   bigint REFERENCES meta.load_batch,
    PRIMARY KEY (parcel_uid, owner_id, capacity, source)
);
CREATE INDEX ON core.parcel_owner (owner_id);

CREATE TABLE core.owner_group (
    group_id        bigint PRIMARY KEY,         -- = smallest owner_id in the group (stable)
    label           text,
    owner_count     integer,
    parcel_count    integer,
    total_acres     numeric(14,3),
    decision_maker_owner_id bigint REFERENCES core.owner,
    decision_maker_score numeric(6,3),
    score_signals   jsonb,                      -- the reasons behind the score
    updated_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE core.owner_group_member (
    owner_id        bigint PRIMARY KEY REFERENCES core.owner ON DELETE CASCADE,
    group_id        bigint NOT NULL REFERENCES core.owner_group ON DELETE CASCADE,
    role            text                        -- e.g. trustee, member, c/o, co-owner
);
CREATE INDEX ON core.owner_group_member (group_id);

CREATE TABLE core.skip_trace_result (
    result_id       bigserial PRIMARY KEY,
    owner_id        bigint NOT NULL REFERENCES core.owner ON DELETE CASCADE,
    vendor          text NOT NULL,
    traced_at       timestamptz NOT NULL DEFAULT now(),
    request_ref     text,
    hit             boolean,
    age             smallint,
    dob             date,
    deceased        boolean,
    cost            numeric(8,4),
    raw             jsonb
);
CREATE INDEX ON core.skip_trace_result (owner_id);

CREATE TABLE core.phone (
    phone_id        bigserial PRIMARY KEY,
    owner_id        bigint NOT NULL REFERENCES core.owner ON DELETE CASCADE,
    phone_e164      text NOT NULL,
    phone_type      text NOT NULL DEFAULT 'unknown' CHECK (phone_type IN ('mobile','landline','voip','unknown')),
    rank            smallint,
    vendor          text,
    result_id       bigint REFERENCES core.skip_trace_result ON DELETE SET NULL,
    do_not_call     boolean,                    -- null = not checked yet
    dnc_checked_at  timestamptz,
    dnc_source      text,
    is_valid        boolean,
    UNIQUE (owner_id, phone_e164)
);

CREATE TABLE core.email (
    email_id        bigserial PRIMARY KEY,
    owner_id        bigint NOT NULL REFERENCES core.owner ON DELETE CASCADE,
    email           text NOT NULL,
    vendor          text,
    result_id       bigint REFERENCES core.skip_trace_result ON DELETE SET NULL,
    UNIQUE (owner_id, email)
);

CREATE TABLE core.relative (
    relative_id     bigserial PRIMARY KEY,
    owner_id        bigint NOT NULL REFERENCES core.owner ON DELETE CASCADE,
    related_name    text NOT NULL,
    relationship    text,
    degree          text CHECK (degree IN ('1st','2nd','associate','unknown')),
    related_owner_id bigint REFERENCES core.owner ON DELETE SET NULL,  -- if they are also in our owner list
    vendor          text,
    result_id       bigint REFERENCES core.skip_trace_result ON DELETE SET NULL
);
CREATE INDEX ON core.relative (owner_id);

CREATE TABLE core.title_finding (
    finding_id      bigserial PRIMARY KEY,
    parcel_uid      bigint NOT NULL REFERENCES core.parcel ON DELETE CASCADE,
    owner_id        bigint REFERENCES core.owner ON DELETE SET NULL,
    instrument_no   text,
    instrument_type text,
    recorded_date   date,
    book            text,
    page            text,
    grantor         text,
    grantee         text,
    mineral_reservation boolean,
    reservation_pct numeric(9,6),
    mineral_owner_name text,
    source_doc      text,
    notes           text,
    entered_by      text NOT NULL DEFAULT current_user,
    entered_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON core.title_finding (parcel_uid);

------------------------------------------------------------------ match
CREATE TABLE match.run (
    run_id          bigserial PRIMARY KEY,
    started_at      timestamptz NOT NULL DEFAULT now(),
    finished_at     timestamptz,
    params          jsonb,
    stats           jsonb
);

CREATE TABLE match.candidate (
    candidate_id    bigserial PRIMARY KEY,
    owner_a         bigint NOT NULL REFERENCES core.owner ON DELETE CASCADE,
    owner_b         bigint NOT NULL REFERENCES core.owner ON DELETE CASCADE,
    link_type       text NOT NULL CHECK (link_type IN ('same_entity','household','entity_link','co_owner','c_o')),
    score           numeric(5,3) NOT NULL,
    reasons         text[] NOT NULL,
    method          text NOT NULL,
    status          text NOT NULL CHECK (status IN ('auto_accepted','needs_review','rejected')),
    run_id          bigint REFERENCES match.run ON DELETE SET NULL,
    CHECK (owner_a < owner_b),
    UNIQUE (owner_a, owner_b, link_type)
);
CREATE INDEX ON match.candidate (owner_b);

CREATE TABLE match.override (                  -- manual decisions always win
    override_id     bigserial PRIMARY KEY,
    owner_a         bigint NOT NULL REFERENCES core.owner ON DELETE CASCADE,
    owner_b         bigint NOT NULL REFERENCES core.owner ON DELETE CASCADE,
    action          text NOT NULL CHECK (action IN ('merge','split')),
    link_type       text NOT NULL DEFAULT 'household',
    note            text,
    created_by      text NOT NULL DEFAULT current_user,
    created_at      timestamptz NOT NULL DEFAULT now(),
    CHECK (owner_a < owner_b),
    UNIQUE (owner_a, owner_b)
);

------------------------------------------------------------------ crm (Close)
CREATE TABLE crm.close_lead (
    group_id        bigint PRIMARY KEY REFERENCES core.owner_group ON DELETE CASCADE,
    close_lead_id   text NOT NULL UNIQUE,
    synced_at       timestamptz,
    payload_hash    text
);
CREATE TABLE crm.close_contact (
    owner_id        bigint PRIMARY KEY REFERENCES core.owner ON DELETE CASCADE,
    close_contact_id text NOT NULL UNIQUE,
    close_lead_id   text,
    synced_at       timestamptz,
    payload_hash    text
);
CREATE TABLE crm.call_outcome (
    outcome_id      bigserial PRIMARY KEY,
    close_activity_id text NOT NULL UNIQUE,
    owner_id        bigint REFERENCES core.owner ON DELETE SET NULL,
    group_id        bigint,
    phone_e164      text,
    outcome         text,
    called_at       timestamptz,
    called_by       text,
    note            text,
    raw             jsonb
);
CREATE TABLE crm.sync_log (
    sync_id         bigserial PRIMARY KEY,
    started_at      timestamptz NOT NULL DEFAULT now(),
    finished_at     timestamptz,
    direction       text CHECK (direction IN ('to_close','from_close')),
    created         integer, updated integer, errors integer,
    detail          jsonb
);

------------------------------------------------------------------ gis
CREATE TABLE gis.area_of_interest (
    aoi_id          bigserial PRIMARY KEY,
    name            text NOT NULL UNIQUE,
    kind            text NOT NULL CHECK (kind IN ('lease_boundary','aoi','other')),
    geom            geometry(MultiPolygon, 4326) NOT NULL,
    source          text,
    loaded_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON gis.area_of_interest USING gist (geom);

CREATE TABLE gis.plss_section (
    township        smallint NOT NULL,
    range           smallint NOT NULL,
    range_dir       text NOT NULL DEFAULT 'W',
    section         smallint NOT NULL,
    geom            geometry(MultiPolygon, 4326),
    PRIMARY KEY (township, range, range_dir, section)
);
CREATE INDEX ON gis.plss_section USING gist (geom);
