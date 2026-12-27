"""Treasury prices and auctions into Parquet files, without a database.

What `treasury-prices` and `treasury-auctions` would write, for a trial of the
sources or for a study on a machine that does not reach the store (the curve of
quant-research).

    python scripts/fetch_treasuries.py --out data/treasuries 2026-12-18 2026-12-23

Writes `auctions.parquet`, and `prices/<day>.parquet` for each day. A day that
is already there with its end-of-day prices is not asked again.
"""

from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path

import pandas as pd

from data_ingest.core.source import Window
from data_ingest.sources._treasurydirect import FedInvest
from data_ingest.sources.treasury_auctions import TreasuryAuctions
from data_ingest.sources.treasury_prices import TreasuryPrices


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("days", nargs="*", type=date.fromisoformat, metavar="DAY")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--no-auctions", action="store_true", help="leave auctions.parquet as it is")
    args = parser.parse_args()

    (args.out / "prices").mkdir(parents=True, exist_ok=True)
    if not args.no_auctions:
        frame = TreasuryAuctions().fetch(Window.everything())
        frame.to_parquet(args.out / "auctions.parquet", index=False)
        print(f"auctions: {len(frame)} rows")

    client = FedInvest()
    missing = 0
    for day in args.days:
        path = args.out / "prices" / f"{day}.parquet"
        if path.exists() and pd.read_parquet(path)["end_of_day"].notna().any():
            print(f"{day}: already there")
            continue
        frames = list(TreasuryPrices().days(Window(start=day, end=day), client))
        if not frames:
            print(f"{day}: no file")
            missing += 1
            continue
        frames[0].to_parquet(path, index=False)
        print(f"{day}: {len(frames[0])} securities, {frames[0]['end_of_day'].isna().sum()} without an end-of-day price",
              flush=True)
    return 1 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main())
