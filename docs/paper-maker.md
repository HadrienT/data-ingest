# The paper market maker

`ingest paper-maker` runs the market maker of `quant-microstructure` on the BTC/USD
book as the capture records it ([order-book-capture.md](order-book-capture.md)). On
paper: no account, no key, no order. The fills are computed from the recorded trades,
and **nobody reacts to its quotes**; what the figures are worth, the settings and where
they come from are in ADR-017 of `quant-microstructure`.

It is a service of its own (`paper-maker` in `docker-compose.yml`) that opens the files
of the capture read-only: stopping it, or its failing, changes nothing to the
recording.

## Starting it

It is behind a profile. With `PAPER_MAKER=1` in `.env`, `scripts/deploy.sh` builds and
starts it; without, nothing does. By hand:

```bash
docker compose build paper-maker && docker compose up -d --no-deps paper-maker
docker compose logs -f paper-maker
docker compose stop paper-maker       # the capture goes on
```

At the start it runs every day whose events are still on the disk and that it has not
finished, the oldest first, then follows the day in progress. A full day takes well
under a minute.

## What it writes

Four tables of the `microstructure` schema, described in
`src/data_ingest/paper_maker/tables.py`: `paper_maker_config` (the settings, under a
`config_id`), `paper_maker_parameters` (what the quotes used and since when, or why
nothing was quoted), `paper_maker_1m` (the account at the end of each minute) and
`paper_maker_fills`. Every row carries the commit of the library.

- **A day starts flat at midnight UTC.** The figures of `paper_maker_1m` run from
  midnight; what is held at the end of a day is valued at the last mid, at no cost. The
  result over several days is the sum of their last minutes (23:59).
- **A minute is closed by the first event of a later one**, on the exchange's time. The
  rows depend on the recording alone: a day followed live and the same day replayed
  later give the same ones (tested).
- **Parameters.** Day D quotes with the calibration of D-1. It is written at about 01:20
  UTC; until then the day uses that of D-2. With neither, it stops quoting and
  `reason` says why. Each change is written before it is used, so that a restart
  replays the day with the same parameters at the same times. A day that was missed and is run
  afterwards uses the calibration of D-1 from midnight.
- **A restart replays the day in progress** from its start; nothing else is saved.
- **A hole of the feed**: `holes` counts them and `unknown_seconds` is their length, since
  midnight. The quotes stay as they were, and a markout that ends in a hole is NULL.
- **Another version of the library** (the pin of `Dockerfile.paper-maker`) replays the
  day in progress; the days before keep the rows and the commit they have. Other
  settings are another `config_id`, and start again from the days on the disk.

## Monitoring

`/health/rows` on port 8080 answers 503 when the last minute written is more than 3
minutes old while the feed is alive; a silent feed is the capture's own alert. Docker's
healthcheck reads it, and quant-platform can probe
`http://paper-market-maker:8080/health/rows` on the `dataplatform` network.
