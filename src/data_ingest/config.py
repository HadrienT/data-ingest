"""Settings, all from the environment so nothing secret lives in the repo."""

from __future__ import annotations

import os
from pathlib import Path

PGHOST = os.getenv("PGHOST", "localhost")
PGPORT = int(os.getenv("PGPORT", "5433"))
PGDATABASE = os.getenv("PGDATABASE", "dataingest")
PGUSER = os.getenv("PGUSER", "dataingest")
PGPASSWORD = os.getenv("PGPASSWORD", "")

#: The ntfy topic told of a source that starts to fail (core/alerts.py), address
#: included. Empty: nobody is told. Whoever knows it can read the topic.
NTFY_URL = os.getenv("NTFY_URL", "")

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
LOG_FORMAT = "%(asctime)s %(levelname)s %(message)s"

#: Files shipped with a source (ticker lists and the like).
DATA_DIR = Path(__file__).parent / "sources" / "data"

#: Files a source reads that may not be published with this repository (the
#: GICS sectors of sp500-sectors). Built on the server, never committed. An
#: empty variable (``REFERENCE_DIR=`` in .env) means the default, as it does
#: for the compose mount.
REFERENCE_DIR = Path(os.getenv("REFERENCE_DIR") or "data/reference")

#: Where the capture service writes its event files, and where the catalogue
#: reads them from.
CAPTURE_DIR = Path(os.getenv("CAPTURE_DIR", "data/capture"))

#: The pairs it records, which `capture-catalogue` expects to find recorded.
CAPTURE_PAIRS = tuple(pair for pair in (os.getenv("CAPTURE_PAIRS") or "btcusd").split(",") if pair)

#: What the whole of it may weigh, in gigabytes, before the oldest days are
#: removed. 0 keeps everything.
CAPTURE_MAX_GB = float(os.getenv("CAPTURE_MAX_GB") or 0)

#: How many days before today keep their files; older days are removed
#: (their sidecars, bars and costs stay). 0 keeps every day.
CAPTURE_MAX_DAYS = int(os.getenv("CAPTURE_MAX_DAYS") or 0)

#: Where the Deribit recorder writes its Parquet files, and where their
#: catalogue reads them from.
DERIBIT_DIR = Path(os.getenv("DERIBIT_DIR") or "data/deribit")

#: What the option boards may weigh, in gigabytes, before the oldest days are
#: removed, and what the trades may weigh before their download stops (nothing
#: of them is removed). 0: no limit.
DERIBIT_BOARDS_MAX_GB = float(os.getenv("DERIBIT_BOARDS_MAX_GB") or 5)
DERIBIT_TRADES_MAX_GB = float(os.getenv("DERIBIT_TRADES_MAX_GB") or 2)


#: Where the Parquet files of the option history go (docs/option-parquet.md),
#: and the free disk under which none is written, in gigabytes: the database
#: is on the same disk.
PARQUET_DIR = Path(os.getenv("PARQUET_DIR") or "data/parquet")
PARQUET_MIN_FREE_GB = float(os.getenv("PARQUET_MIN_FREE_GB") or 5)


def dsn() -> str:
    """libpq connection string built from the PG* environment variables."""
    password = f" password={PGPASSWORD}" if PGPASSWORD else ""
    return f"host={PGHOST} port={PGPORT} dbname={PGDATABASE} user={PGUSER}{password}"


def require(name: str) -> str:
    """Reads a credential a source cannot work without."""
    value = os.getenv(name)
    if not value:
        raise RuntimeError(
            f"{name} is not set. Copy .env.example to .env and fill it in, "
            f"or export {name} before running."
        )
    return value
