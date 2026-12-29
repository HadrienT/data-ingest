"""scripts/diagnose_parity.py against a real Postgres: each section finds the
defect planted in synthetic chains (#83, #117, #120)."""

import importlib.util
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from synthetic_options import DAY, SPOT, SPY_DIVIDENDS, SPY_SPOT, spx_chain, spy_chain
from test_options_chain_history_iv_db import SCHEMA, _HistoryIV, _store_history, clean, db  # noqa: F401

from data_ingest.core.runner import run_source
from data_ingest.core.source import Window
from data_ingest.options import parquet_copy
from data_ingest.sources import options_chain_history_iv as hiv
from data_ingest.sources import options_chain_iv as iv

pytestmark = pytest.mark.postgres

_spec = importlib.util.spec_from_file_location(
    "diagnose_parity", Path(__file__).resolve().parents[2] / "scripts" / "diagnose_parity.py")
diagnose = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = diagnose  # its functions are sent to the workers by name
_spec.loader.exec_module(diagnose)

BEFORE, SHORT, NOISY = DAY - timedelta(days=1), date(2026, 12, 11), date(2027, 6, 17)


def _rows(text: str) -> list:
    """The Markdown tables of `text`, as dictionaries."""
    rows, header = [], None
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip("|").split("|")]
        if not line.startswith("|"):
            header = None
        elif header is None:
            header = cells
        elif not line.startswith("|---"):
            rows.append(dict(zip(header, cells)))
    return rows


def test_each_section_finds_the_planted_defect(db, clean, monkeypatch, capsys, tmp_path):  # noqa: F811
    monkeypatch.setattr(iv, "_closes", lambda *_: {"^GSPC": SPOT})
    # The close is 25 bp away from the quotes' moment.
    monkeypatch.setattr(hiv, "raw_closes", lambda *_: {"SPY": SPY_SPOT / 1.0025})
    monkeypatch.setattr(iv, "_dividend_history", lambda *_: {"SPY": SPY_DIVIDENDS})
    index, spy = spx_chain(noisy_expiry=NOISY), spy_chain(expiries=(SHORT,))
    index = index[index["root"] == "SPX"]
    # OptionsDX's calls of DAY scatter by several half-spreads; the mirror's do not.
    broken = spy.copy()
    calls = broken["option_type"] == "call"
    shift = np.where(np.arange(calls.sum()) % 2, 1.0, -1.0) * 0.4 * (broken.loc[calls, "ask"] - broken.loc[calls, "bid"]) * 6
    broken.loc[calls, "bid"] = (broken.loc[calls, "bid"] + shift).clip(lower=0.01)
    broken.loc[calls, "ask"] = (broken.loc[calls, "ask"] + shift).clip(lower=0.02)
    _store_history(db, "optionsdx", BEFORE, pd.concat([index, spy], ignore_index=True))
    _store_history(db, "optionsdx", DAY, pd.concat([index, broken], ignore_index=True))
    for day in (BEFORE, DAY):
        _store_history(db, "github-mirror", day, spy)
    run_source(db, _HistoryIV(), Window(start=BEFORE, end=DAY))

    out = {}
    for section in diagnose.SECTIONS:
        assert diagnose.main(["--section", section, "--every", "1"], schema=SCHEMA) == 0
        out[section] = _rows(capsys.readouterr().out)

    # The same report from the Parquet files, the tables gone.
    monkeypatch.setattr(parquet_copy, "SCHEMA", SCHEMA)
    with db.connect() as conn:
        conn.execute(f"UPDATE {SCHEMA}.chain_history_loads l SET row_count = (SELECT count(*) FROM {SCHEMA}.chain_history h "
                     "WHERE (h.source, h.date, h.ticker) = (l.source, l.date, l.ticker))")
    with parquet_copy.connect(db.dsn) as conn:
        assert parquet_copy.copy(conn, tmp_path).problems == []
    with db.connect() as conn:
        conn.execute(f"DROP TABLE {SCHEMA}.chain_history, {SCHEMA}.chain_history_iv")
    with monkeypatch.context() as files:
        files.setenv("OPTION_STORE", "files")
        files.setenv("PARQUET_DIR", str(tmp_path))
        for section in diagnose.SECTIONS:
            assert diagnose.main(["--section", section, "--every", "1"], schema=SCHEMA) == 0
            assert _rows(capsys.readouterr().out) == out[section]

    versions = {(r["source"], r["index"], r["method_version"], r["loads"]) for r in out["versions"]}
    assert ("github-mirror", "False", str(iv.AMERICAN_METHOD_VERSION), "2") in versions

    by_year = next(r for r in out["etf"] if "violating" in r)
    assert (by_year["sessions"], by_year["violating"]) == ("2", "1")
    sides = {r["violates"]: r for r in out["etf"] if "violates" in r}
    assert float(sides["True"]["points"]) > 1 > float(sides["False"]["points"])
    assert float(sides["True"]["mirror_points"]) < 1
    assert float(sides["True"]["call_off_mirror"]) > 1 > float(sides["True"]["put_off_mirror"])
    assert [r["date"] for r in out["etf"] if "date" in r] == [str(DAY)]

    verdicts = {r["verdict"]: r for r in out["spx"] if "forward_gap_bp p90" in r and "by own" not in r and "by near" not in r}
    assert set(verdicts) == {"accepted", "parity_dispersion"} and verdicts["parity_dispersion"]["expiries"] == "2"
    assert float(verdicts["parity_dispersion"]["points"]) > 1 and float(verdicts["parity_dispersion"]["own"]) > 1
    assert float(verdicts["parity_dispersion"]["off_smile"]) > float(verdicts["accepted"]["off_smile"])

    mirror = next(r for r in out["bounds"] if r["source"] == "github-mirror")
    assert float(mirror["at the close, %"]) > 20 and float(mirror["at the implied spot, %"]) == 0
    assert float(mirror["bit 16 stored, %"]) == 0


def test_off_smile_judges_a_quote_by_its_neighbours():
    k = np.linspace(-0.02, 0.02, 9)
    vol, vega, half = 0.2 - 0.3 * k, np.full(9, 10.0), np.full(9, 0.05)
    assert np.nansum(diagnose.off_smile(k, vol, vega, half)) == 0
    vol[4] += 0.02  # 0.2 of price, four half-spreads; its neighbours each see half of it
    off = diagnose.off_smile(k, vol, vega, half)
    assert np.isnan(off[[0, -1]]).all() and list(np.flatnonzero(off == 1)) == [3, 4, 5]
    assert np.isnan(diagnose.off_smile(k[:2], vol[:2], vega[:2], half[:2])).all()
