-- One index for options.chain_history_iv instead of two: its primary key, a
-- ticker's days first (docs/sources.md, "The key of the history's vols").
-- No row changes, and the key refuses a duplicate all along.
--
-- Run once, after the deploy of the code that declares this key (the code
-- before it would create the second index again), with no computation of the
-- history running. Readers go on, but for the last step, which waits for them
-- at most 10 seconds and holds them for an instant:
--
--   docker exec -i data-ingest-postgres sh -c 'psql -v ON_ERROR_STOP=1 -U $POSTGRES_USER -d $POSTGRES_DB' \
--     < scripts/reorder_chain_history_iv_key.sql
--
-- If it stops, the table is as it was, and running it again starts over.
\timing on
SET maintenance_work_mem = '512MB';
SET max_parallel_maintenance_workers = 1;

DROP INDEX CONCURRENTLY IF EXISTS options.chain_history_iv_key_new;
CREATE UNIQUE INDEX CONCURRENTLY chain_history_iv_key_new
    ON options.chain_history_iv (source, ticker, date, expiry, root, option_type, strike);

BEGIN;
SET LOCAL lock_timeout = '10s';
ALTER TABLE options.chain_history_iv
    DROP CONSTRAINT chain_history_iv_pkey,
    ADD CONSTRAINT chain_history_iv_pkey PRIMARY KEY USING INDEX chain_history_iv_key_new;
DROP INDEX IF EXISTS options.chain_history_iv_source_ticker_date_idx;
COMMIT;

SELECT indexrelid::regclass AS index, pg_size_pretty(pg_relation_size(indexrelid)) AS size, indisvalid, indisprimary
FROM pg_index WHERE indrelid = 'options.chain_history_iv'::regclass;
