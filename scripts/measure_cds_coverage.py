"""What DTCC's public files say of the CDS of large note issuers.

The figures of the docstring of `sources/dtcc_cds_trades.py` and of
docs/sources.md. Downloads the files itself; reads and writes no database.
Prints counts and ratios only, no trade.

1. `banks`: per bank, the new senior trades, the weekdays that have one, and
   the weekdays that have one with a published spread. Trades cancelled in the
   period are left out, and a trade reported twice counts once.
2. `upfront`: is the upfront of a capped row in proportion to the capped
   notional? On the rows of the platform that publishes both the spread and
   the upfront, the upfront published over the one a flat hazard rate gives for
   that spread and the published notional. Close to 1: yes. The formula is a
   rough one (flat 3.7 % rate, 40 % recovery), good to a few percent.

    python scripts/measure_cds_coverage.py --since 2026-11-11 --until 2026-12-25
"""

from __future__ import annotations

import argparse
import math
from collections import Counter
from datetime import date

import pandas as pd

from data_ingest.core.source import Window
from data_ingest.sources.dtcc_cds_trades import DtccCdsTrades

#: RED entity code -> bank. The codes are the ones of the files.
BANKS = {
    "0G655D": "Bank of America", "189BFD": "Citigroup", "3B955H": "Goldman Sachs", "4C933G": "JPMorgan Chase",
    "678B8A": "Morgan Stanley", "9DDGBA": "Wells Fargo", "GG8839": "Barclays PLC", "HL629G": "UBS Group",
    "4E46A8": "HSBC Holdings", "05ABBF": "BNP Paribas", "8B69AP": "Societe Generale", "FH49GG": "Credit Agricole",
    "2H6677": "Deutsche Bank",
}
RATE, RECOVERY = 0.037, 0.4


def entity_of_upi(rows: pd.DataFrame) -> dict:
    """upi -> the RED entity its rows name, when nine in ten agree. The others
    are catch-alls that cover several issuers."""
    seen: dict = {}
    for upi, red in zip(rows["upi"], rows["red_entity"]):
        if red is not None:
            seen.setdefault(upi, Counter())[red] += 1
    return {upi: names.most_common(1)[0][0] for upi, names in seen.items()
            if names.most_common(1)[0][1] >= 0.9 * names.total()}


def model_upfront(spread: float, coupon: float, traded: date, maturity: date) -> float:
    """What the protection buyer pays per unit of notional, accrued coupon
    deducted, under a flat hazard rate spread / (1 - recovery)."""
    hazard = spread / (1 - RECOVERY)
    months = [(year, month) for year in range(traded.year - 1, maturity.year + 1) for month in (3, 6, 9, 12)]
    dates = [date(year, month, 20) for year, month in months]
    start = max(day for day in dates if day <= traded)
    value = 0.0
    schedule = [day for day in dates if start <= day <= maturity]
    for first, last in zip(schedule, schedule[1:]):
        begin, end = max(0, (first - traded).days) / 365, (last - traded).days / 365
        accrual = (last - first).days / 360
        dead = math.exp(-hazard * begin) - math.exp(-hazard * end)
        value += (1 - RECOVERY) * dead * math.exp(-RATE * (begin + end) / 2)
        value -= coupon * accrual * (math.exp(-(RATE + hazard) * end) + dead / 2 * math.exp(-RATE * (begin + end) / 2))
    return value


def upfront_ratio(row) -> float | None:
    """Published over modelled upfront, for the standard coupon (1 % or 5 %)
    that fits best: these rows do not carry their coupon."""
    ratios = []
    for coupon in (0.01, 0.05):
        expected = abs(model_upfront(row.spread, coupon, row.execution_timestamp.date(), row.maturity)) * row.notional
        if expected > 0:
            ratios.append(row.upfront / expected)
    return min(ratios, key=lambda r: abs(r - 1), default=None)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--since", type=date.fromisoformat, required=True)
    parser.add_argument("--until", type=date.fromisoformat, required=True)
    args = parser.parse_args()

    rows = DtccCdsTrades().fetch(Window(start=args.since, end=args.until))
    new = rows[(rows["action_type"] == "NEWT") & (rows["event_type"] == "TRAD")].copy()
    entities = entity_of_upi(rows)
    new["entity"] = [red or entities.get(upi) for red, upi in zip(new["red_entity"], new["upi"])]
    print(f"{len(rows)} messages, {len(new)} new trades: {int(new['red_entity'].notna().sum())} name their entity, "
          f"{int(new['entity'].notna().sum())} once linked by upi")
    changed = rows[rows["action_type"].isin(["CORR", "EROR"])]["original_dissemination_id"]
    print(f"{int(new['dissemination_id'].isin(set(changed)).sum())} new trades corrected or cancelled in the period")

    weekdays = [day.date() for day in pd.bdate_range(args.since, args.until)]
    # A decimal spread in a CDS's range: see the source's docstring.
    new["quoted"] = [s is not None and n == "3" and 0 < s < 0.1 for s, n in zip(new["spread"], new["spread_notation"])]
    new["day"] = [t.date() if t is not None else None for t in new["execution_timestamp"]]
    cancelled = set(rows[rows["action_type"] == "EROR"]["original_dissemination_id"])
    senior = new[new["product"].str.endswith(" Sr") & new["day"].isin(weekdays)
                 & ~new["dissemination_id"].isin(cancelled)]
    senior = senior.drop_duplicates(["execution_timestamp", "upi", "maturity", "notional", "spread", "upfront"])
    print(f"\n{'senior CDS, ' + str(len(weekdays)) + ' weekdays':<28}{'trades':>8}{'days':>6}{'days with a spread':>20}")
    for red, bank in BANKS.items():
        own = senior[senior["entity"] == red]
        print(f"{bank:<28}{len(own):>8}{own['day'].nunique():>6}{own[own['quoted']]['day'].nunique():>20}")

    both = new[new["quoted"] & new["upfront"].notna() & (new["platform"] == "GSBS") & (new["currency"] == "USD")
               & new["notional"].notna()]
    print("\npublished upfront / upfront of the published spread and notional")
    for capped in (True, False):
        ratios = pd.Series([upfront_ratio(row) for row in both[both["notional_capped"] == capped].itertuples()],
                           dtype=float).dropna()
        if len(ratios):
            low, median, high = ratios.quantile([0.1, 0.5, 0.9])
            print(f"  notional {'capped' if capped else 'in full'}: {len(ratios)} trades, median {median:.3f}, "
                  f"8 in 10 between {low:.3f} and {high:.3f}")


if __name__ == "__main__":
    main()
