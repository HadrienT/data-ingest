"""Rows sent to Postgres in the binary format of COPY, a column at a time.

psycopg converts a row at a time, one Python object per value: on a day of
option chains that costs more than what Postgres does with the rows. The
format is the one of the documentation of COPY ("Binary Format"): a header,
then per row the number of fields and each field as its length, -1 for a NULL,
and its bytes, big-endian.

Doubles pass as their eight bytes, so a value is stored exactly as with
psycopg, whose text is the shortest that reads back the same double.
"""

from __future__ import annotations

from datetime import date
from typing import Sequence, Tuple

import numpy as np
import pandas as pd
from psycopg import sql

from .spec import Column

_HEADER = b"PGCOPY\n\xff\r\n\x00" + bytes(8)
_TRAILER = b"\xff\xff"
#: Day zero of Postgres's dates.
_EPOCH = date(2000, 1, 1).toordinal()


def _payload(column: Column, values: pd.Series) -> Tuple[np.ndarray, np.ndarray]:
    """(the values' bytes, one row each at the widest's width; their lengths,
    -1 for a NULL)."""
    missing = values.isna().to_numpy()
    if column.type == "DOUBLE PRECISION":
        # As everywhere in the engine: a NaN is a NULL where the column takes one.
        missing = missing & column.nullable
        data = values.to_numpy(dtype=float).astype(">f8")
        width = np.full(len(values), 8)
    elif column.type == "INTEGER":
        whole = np.where(missing, 0, values.to_numpy(dtype=float, na_value=np.nan))
        if (whole != np.round(whole)).any() or (np.abs(whole) > np.iinfo(np.int32).max).any():
            raise ValueError(f"{column.name}: not 32-bit integers")
        data = whole.astype(">i4")
        width = np.full(len(values), 4)
    elif column.type in ("TEXT", "DATE"):
        codes, distinct = pd.factorize(values.to_numpy(dtype=object))  # -1 for a missing value
        if column.type == "DATE":
            encoded = [np.array(v.toordinal() - _EPOCH, dtype=">i4").tobytes() for v in distinct]
        else:
            encoded = [v.encode() for v in distinct]
        encoded.append(b"")
        widest = max(1, *map(len, encoded))
        data = np.frombuffer(b"".join(v.ljust(widest, b"\0") for v in encoded), dtype=f"V{widest}")[codes]
        width = np.array([len(v) for v in encoded])[codes]
    else:
        raise ValueError(f"{column.name}: no binary form for {column.type}")
    raw = np.ascontiguousarray(data).view(np.uint8).reshape(len(values), data.dtype.itemsize)
    return raw, np.where(missing, -1, width)


def encode(columns: Sequence[Column], frame: pd.DataFrame) -> bytes:
    """The rows of `frame`, its `columns`, as a binary COPY FROM takes them."""
    count = len(frame)
    fields = {c.name: _payload(c, frame[c.name]) for c in columns}
    size = 2 + sum(4 + raw.shape[1] for raw, _ in fields.values())
    rows = np.empty((count, size), dtype=np.uint8)
    kept = np.ones((count, size), dtype=bool)
    rows[:, :2] = np.frombuffer(np.array(len(columns), dtype=">i2").tobytes(), dtype=np.uint8)
    at = 2
    for raw, length in fields.values():
        rows[:, at:at + 4] = length.astype(">i4").view(np.uint8).reshape(count, 4)
        at += 4
        end = at + raw.shape[1]
        rows[:, at:end] = raw
        if (length < raw.shape[1]).any():
            kept[:, at:end] = np.arange(raw.shape[1]) < length[:, None]
        at = end
    return b"".join((_HEADER, (rows if kept.all() else rows[kept]).tobytes(), _TRAILER))


def write(cur, table: sql.Composable, columns: Sequence[Column], frame: pd.DataFrame) -> int:
    """Adds the rows of `frame` to `table`. Returns how many."""
    names = sql.SQL(", ").join(sql.Identifier(c.name) for c in columns)
    with cur.copy(sql.SQL("COPY {} ({}) FROM STDIN (FORMAT binary)").format(table, names)) as copy:
        copy.write(encode(columns, frame))
    return cur.rowcount
