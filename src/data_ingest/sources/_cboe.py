"""Cboe's published index histories: the CSV behind each of its index pages,
one value per day, read by `final-settlements` and `cboe-strategy-indices`.

Leading underscore so the registry's auto-discovery skips this module.
Cboe's website terms apply: free to read, not to redistribute.
"""

from __future__ import annotations

import csv
import io
import logging
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Dict

logger = logging.getLogger("data_ingest.cboe")

CBOE_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/{symbol}_History.csv"

Series = Dict[date, Decimal]


def parse_history(text: str) -> Series:
    """Date -> value of a Cboe history CSV: the `<SYMBOL>` column, or CLOSE
    when the file has OHLC. A day given twice with two values is dropped
    (logged): which one is right cannot be told."""
    reader = csv.DictReader(io.StringIO(text))
    fields = reader.fieldnames or []
    column = "CLOSE" if "CLOSE" in fields else (fields[-1] if fields else None)
    values: Series = {}
    conflicting = set()
    for row in reader:
        try:
            day = datetime.strptime(row["DATE"].strip(), "%m/%d/%Y").date()
            value = Decimal(row[column].strip())
        except (KeyError, ValueError, InvalidOperation, AttributeError):
            continue
        if not value.is_finite() or value <= 0:
            continue
        if day in values and values[day] != value:
            conflicting.add(day)
        values[day] = value
    for day in conflicting:
        logger.error("Cboe: %s on %s is given twice with two values, not used", column, day)
        values.pop(day)
    return values
