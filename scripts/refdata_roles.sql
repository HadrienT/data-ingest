-- Read-only access to the reference data (`refdata`) for quant-trading
-- (data-ingest#43, quant-trading ADR-011). Safe to run again.
--
-- Run once, as the role the sources write with (PGUSER, `dataingest`), so the
-- default privileges below apply to the tables it creates later:
--
--   docker exec -i data-ingest-postgres \
--     psql -U dataingest -d dataingest -v ON_ERROR_STOP=1 < scripts/refdata_roles.sql
--
-- `refdata_reader` is a group (NOLOGIN): SELECT on every table and view of
-- `refdata`, present and future, nothing else. The role quant-trading logs in
-- with is a member, created out of band so its password never sits in a file:
--
--   CREATE ROLE quant_trading LOGIN PASSWORD '...' IN ROLE refdata_reader;

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'refdata_reader') THEN
        CREATE ROLE refdata_reader NOLOGIN;
    END IF;
END
$$;

CREATE SCHEMA IF NOT EXISTS refdata;
GRANT USAGE ON SCHEMA refdata TO refdata_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA refdata TO refdata_reader;
ALTER DEFAULT PRIVILEGES IN SCHEMA refdata GRANT SELECT ON TABLES TO refdata_reader;
