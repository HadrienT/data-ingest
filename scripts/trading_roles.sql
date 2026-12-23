-- Read-only access to market data for quant-trading (#65). Safe to run again.
--
-- After scripts/refdata_roles.sql, and as the same role (PGUSER, `dataingest`):
--
--   docker exec -i data-ingest-postgres \
--     psql -U dataingest -d dataingest -v ON_ERROR_STOP=1 -1 < scripts/trading_roles.sql
--
-- `trading_reader` is a group (NOLOGIN). It is a member of `refdata_reader`, and
-- can SELECT from the five tables below, nothing else in `prices` and `options`:
-- the tables are named, and no default privilege is set, so a new table of
-- those schemas stays closed until it is added here. A missing table is an error.
-- The script only adds: a table taken off the list needs its own REVOKE.
--
-- The role quant-trading logs in with is a member, created out of band so its
-- password never sits in a file (docs/refdata.md, "Read-only access").

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'trading_reader') THEN
        CREATE ROLE trading_reader NOLOGIN;
    END IF;
END
$$;

GRANT refdata_reader TO trading_reader;
GRANT USAGE ON SCHEMA prices, options TO trading_reader;
-- The settlements a futures decision is taken on (quant-trading ADR-028).
GRANT SELECT ON prices.index_futures_daily TO trading_reader;
-- The rates, dividends and vols the option book is valued with (ADR-025, ADR-028).
GRANT SELECT ON
    options.chain_iv_loads,
    options.chain_iv_expiries,
    options.chain_iv_dividends,
    options.chain_iv
TO trading_reader;
