"""final-settlements: a value is written only when it can be stated, and the
classes settling on one value are written together."""

import logging
from datetime import date
from decimal import Decimal

from data_ingest.core.source import Window
from data_ingest.sources import final_settlements as fs


def history(**series):
    full = {symbol: {} for symbol in fs.SYMBOLS}
    for symbol, values in series.items():
        full[symbol] = {day: Decimal(str(v)) for day, v in values.items()}
    return full


NOV = date(2026, 11, 20)  # a monthly expiry, not a quarterly one
SEP = date(2026, 9, 18)  # a quarterly expiry


def by_class(rows):
    return {(r["trading_class"], r["expiry"]): r["value"] for r in rows}


def test_parse_history_reads_the_series_or_the_close_and_drops_conflicts(caplog):
    text = "DATE,SET\n11/19/2026,7391.790000\n11/20/2026,7160.810000\n11/20/2026,7160.900000\n11/23/2026,bad\n"
    assert fs.parse_history(text) == {date(2026, 11, 19): Decimal("7391.790000")}
    ohlc = "DATE,OPEN,HIGH,LOW,CLOSE\n11/20/2026,715.04,719.87,688.27,691.040000\n"
    assert fs.parse_history(ohlc) == {date(2026, 11, 20): Decimal("691.040000")}


def test_monthly_and_quarterly_classes():
    h = history(SET={NOV: 7160.81, SEP: 7657.35}, SPX={NOV: 6910.39, SEP: 7650.5},
                RLS={NOV: 2631.72, SEP: 2873.23}, XSP={NOV: 691.04, SEP: 765.05})
    rows = by_class(fs.settlement_rows(h, date(2026, 9, 18), date(2026, 11, 20)))
    assert rows[("SPX", NOV)] == Decimal("7160.81")
    assert ("ES", NOV) not in rows and ("RTY", NOV) not in rows
    for cls in ("SPX", "ES", "MES"):
        assert rows[(cls, SEP)] == Decimal("7657.35")
    assert rows[("RTY", SEP)] == rows[("M2K", SEP)] == Decimal("2873.23")
    assert rows[("SPXW", NOV)] == Decimal("6910.39") and rows[("XSP", NOV)] == Decimal("691.04")
    assert not any(cls in ("NQ", "MNQ") for cls, _ in rows)  # no XQO given


def test_nasdaq_futures_settle_on_xqo_checked_against_the_close():
    h = history(XQO={SEP: 29613.68, NOV: 26000.0}, NDX={SEP: 29644.17, NOV: 26100.0})
    rows = by_class(fs.settlement_rows(h, SEP, NOV))
    assert rows[("NQ", SEP)] == rows[("MNQ", SEP)] == Decimal("29613.68")
    assert ("NQ", NOV) not in rows  # not a quarterly expiry
    far = history(XQO={SEP: 35000.0}, NDX={SEP: 29644.17})
    assert not any(cls == "NQ" for cls, _ in by_class(fs.settlement_rows(far, SEP, SEP)))


def test_spxo_settles_on_the_soq_of_its_listed_expiries(caplog):
    """#139: a Wednesday no rule gives, a third Friday shared with SPX, one
    past the window and one that is not a session."""
    wednesday, sunday = date(2026, 11, 18), date(2026, 11, 15)
    h = history(SET={wednesday: 7101.5, NOV: 7160.81, sunday: 7000.0}, SPX={wednesday: 7110.0, NOV: 6910.39})
    listed = {"SPXO": [NOV, wednesday, wednesday, sunday, date(2026, 12, 16)]}
    rows = by_class(fs.settlement_rows(h, date(2026, 11, 9), NOV, listed))
    assert {k: v for k, v in rows.items() if k[0] == "SPXO"} == {
        ("SPXO", wednesday): Decimal("7101.5"), ("SPXO", NOV): Decimal("7160.81")}
    assert rows[("SPX", NOV)] == rows[("SPXO", NOV)] and ("SPX", wednesday) not in rows
    assert "2026-11-15, not a trading day" in caplog.text
    # The checks of the other SOQs hold: far from the close, no row.
    far = history(SET={wednesday: 9000.0}, SPX={wednesday: 7110.0})
    assert not [r for r in fs.settlement_rows(far, wednesday, wednesday, listed) if r["trading_class"] == "SPXO"]


def test_parse_fred_skips_empty_days():
    text = "observation_date,NASDAQXQO\n2026-09-18,29613.68\n2026-09-21,\n"
    assert fs.parse_fred(text) == {SEP: Decimal("29613.68")}


def test_a_holiday_friday_settles_on_thursday():
    juneteenth_eve = date(2026, 6, 18)
    h = history(SET={juneteenth_eve: 7508.43}, SPX={juneteenth_eve: 7500.58})
    rows = by_class(fs.settlement_rows(h, date(2026, 6, 1), date(2026, 6, 30)))
    assert rows[("ES", juneteenth_eve)] == Decimal("7508.43")
    assert not any(expiry == date(2026, 6, 19) for _, expiry in rows)


def test_a_non_trading_day_row_is_never_read():
    sunday = date(2026, 12, 6)
    h = history(SPX={date(2026, 12, 4): 7297.07, sunday: 7297.07}, XSP={sunday: 729.71})
    rows = by_class(fs.settlement_rows(h, date(2026, 12, 4), date(2026, 12, 7)))
    assert set(rows) == {("SPXW", date(2026, 12, 4))}


def test_unpublished_missing_or_implausible_values_give_no_row(caplog):
    caplog.set_level(logging.ERROR)
    # not published yet: no row, no error
    assert fs.settlement_rows(history(SET={SEP - date.resolution: 1}), SEP, SEP) == []
    assert not caplog.records
    # the file goes past the expiry without it: no row, an error
    h = history(SET={date(2026, 9, 17): 7600, date(2026, 9, 21): 7700})
    assert not [r for r in fs.settlement_rows(h, SEP, SEP) if r["trading_class"] == "ES"]
    assert "SET has no value for 2026-09-18" in caplog.text
    # an SOQ far from the day's close: SPX, ES and MES all without a row
    h = history(SET={SEP: 9000}, SPX={SEP: 7650.5}, XSP={SEP: 765.05})
    rows = by_class(fs.settlement_rows(h, SEP, SEP))
    assert set(rows) == {("SPXW", SEP), ("XSP", SEP)}
    # XSP that is not SPX / 10: SPXW kept, XSP not
    h = history(SPX={SEP: 7650.5}, XSP={SEP: 765.10})
    assert set(by_class(fs.settlement_rows(h, SEP, SEP))) == {("SPXW", SEP)}


def test_no_row_before_a_product_was_listed():
    sep2016 = date(2016, 9, 16)
    h = history(SET={sep2016: 2139.12}, SPX={sep2016: 2139.16}, RLS={sep2016: 1236.0})
    classes = {cls for cls, _ in by_class(fs.settlement_rows(h, sep2016, sep2016))}
    assert classes == {"SPX", "ES"}


def test_a_run_reads_cboe_and_fred_and_frames_the_rows():
    files = {
        "SET": "DATE,SET\n09/18/2026,7657.350000\n",
        "RLS": "DATE,RLS\n09/18/2026,2873.230000\n",
        "SPX": "DATE,SPX\n09/18/2026,7650.500000\n",
        "XSP": "DATE,OPEN,HIGH,LOW,CLOSE\n09/18/2026,1,1,1,765.050000\n",
        "RUT": "DATE,RUT\n09/18/2026,2860.396500\n",
        "NASDAQXQO": "observation_date,NASDAQXQO\n2026-09-18,29613.68\n",
        "NASDAQ100": "observation_date,NASDAQ100\n2026-09-18,29644.170\n",
    }

    def get(url):
        if "fredgraph" in url:
            return files[url.split("id=")[1]]
        return files[url.rsplit("/", 1)[1].split("_")[0]]

    source = fs.FinalSettlements(get=get)
    frame = source._rows(*source._span(Window(start=SEP, end=SEP)), {})
    assert list(frame.columns) == ["trading_class", "expiry", "value"]
    assert sorted(frame["trading_class"]) == ["ES", "M2K", "MES", "MNQ", "NQ", "RTY", "SPX", "SPXW", "XSP"]


def test_table_is_what_quant_trading_reads():
    table = fs.FinalSettlements.table
    assert table.qualified == "refdata.final_settlements"
    assert table.column_names == ["trading_class", "expiry", "value"]
    assert table.primary_key == ("trading_class", "expiry")
