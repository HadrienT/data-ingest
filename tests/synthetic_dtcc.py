"""Synthetic DTCC interest-rate files and a bucket that serves them: no real
trade, the rates are made up."""

import csv
import io
import zipfile
from datetime import date, timedelta

USD, ESTR, EURIBOR = "NA/Swap OIS USD", "NA/Swap OIS EUR", "NA/Swap Fxd Flt EUR"

COLUMNS = ("Action type", "Event type", "Execution Timestamp", "Effective Date", "Expiration Date",
           "Fixed rate-Leg 1", "Fixed rate-Leg 2", "Other payment amount", "Non-standardized term indicator",
           "UPI FISN")


def swaps(day: date, product: str, tenor: int, *rates: float) -> list:
    """One spot-starting, at-market swap per rate."""
    start = day + timedelta(days=2)
    return [("NEWT", "TRAD", f"{day}T10:00:00Z", start, start + timedelta(days=round(365.25 * tenor)),
             rate, "", "", "FALSE", product) for rate in rates]


def file_of(rows: list) -> bytes:
    text = io.StringIO()
    csv.writer(text).writerows([COLUMNS, *rows])
    zipped = io.BytesIO()
    with zipfile.ZipFile(zipped, "w") as archive:
        archive.writestr("CFTC_CUMULATIVE_RATES.csv", text.getvalue())
    return zipped.getvalue()


class Bucket:
    """Stands in for `requests.get` on DTCC's bucket. `files` maps a day to
    its rows, to an S3 error code (403), to an HTTP status, or to a (status,
    body) sent as it is; a day it does not know was never published."""

    def __init__(self, files: dict):
        self.files, self.asked = files, []

    def __call__(self, url, **_):
        day = date(*map(int, url[-len("2025_06_02.zip"):-len(".zip")].split("_")))
        self.asked.append(day)
        found = self.files.get(day, "AccessDenied")
        if isinstance(found, int):
            return _Reply(found, b"")
        if isinstance(found, tuple):
            return _Reply(*found)
        if isinstance(found, str):
            return _Reply(403, f"<?xml version=\"1.0\"?>\n<Error><Code>{found}</Code></Error>".encode())
        return _Reply(200, file_of(found))


class _Reply:
    def __init__(self, status: int, content: bytes):
        self.status_code, self.content = status, content

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")
