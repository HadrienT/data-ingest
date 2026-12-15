"""Synthetic ThetaData end-of-day files, in the API's CSV format: no real
quote."""

import gzip

from data_ingest.sources import _chain_history as history

THETA_HEADER = ",".join(history.THETADATA_COLUMNS)


def theta_line(root, expiry, strike, right, day="2026-04-14", traded=True, bid=1.0, ask=1.2):
    last_trade = f"{day}T15:41:59.471" if traded else f"{day}T00:00:00.000"
    count, volume, close = (3, 41, 1.1) if traded else (0, 0, 0.0)
    return (f'"{root}","{expiry}",{strike:.3f},"{right}",{day}T17:24:03.613,{last_trade},'
            f"0.00,0.00,0.00,{close:.2f},{volume},{count},7,5,{bid:.2f},50,4,5,{ask:.2f},50")


def write_theta(path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(("\n".join([THETA_HEADER, *lines]) + "\n").encode()))
