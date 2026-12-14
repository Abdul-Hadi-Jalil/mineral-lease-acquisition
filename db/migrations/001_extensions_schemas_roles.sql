-- 001: extensions, schemas, roles
-- Roles are created by db/loader/migrate.py (passwords come from Secrets Manager),
-- this file only grants rights. Safe to re-run.

CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS fuzzystrmatch;
CREATE EXTENSION IF NOT EXISTS unaccent;

-- the owner role must be grantable by the master user to own schemas
GRANT landco_owner TO CURRENT_USER;

CREATE SCHEMA IF NOT EXISTS meta    AUTHORIZATION landco_owner;
CREATE SCHEMA IF NOT EXISTS raw     AUTHORIZATION landco_owner;
CREATE SCHEMA IF NOT EXISTS staging AUTHORIZATION landco_owner;
CREATE SCHEMA IF NOT EXISTS core    AUTHORIZATION landco_owner;
CREATE SCHEMA IF NOT EXISTS match   AUTHORIZATION landco_owner;
CREATE SCHEMA IF NOT EXISTS crm     AUTHORIZATION landco_owner;
CREATE SCHEMA IF NOT EXISTS gis     AUTHORIZATION landco_owner;

REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT CONNECT ON DATABASE landco TO landco_loader, landco_readonly;

-- loader: read/write data in every project schema (no DDL)
GRANT USAGE ON SCHEMA meta, raw, staging, core, match, crm, gis TO landco_loader;
-- readonly: read everything except raw (raw is for re-parsing only)
GRANT USAGE ON SCHEMA meta, staging, core, match, crm, gis TO landco_readonly;

-- default privileges for every table/sequence the owner creates later
ALTER DEFAULT PRIVILEGES FOR ROLE landco_owner IN SCHEMA meta, raw, staging, core, match, crm, gis
    GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE ON TABLES TO landco_loader;
ALTER DEFAULT PRIVILEGES FOR ROLE landco_owner IN SCHEMA meta, raw, staging, core, match, crm, gis
    GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO landco_loader;
ALTER DEFAULT PRIVILEGES FOR ROLE landco_owner IN SCHEMA meta, staging, core, match, crm, gis
    GRANT SELECT ON TABLES TO landco_readonly;
