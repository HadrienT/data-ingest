"""dtcc-cds-trades: the parser on rows recorded from the real files of
2026-12-14 to 2026-12-18 (columns trimmed to the ones read), the source's
contract and its schedule. The `network` test at the bottom
downloads a real day."""

import csv
import io
from datetime import date, datetime, timedelta, timezone

import pytest

from data_ingest import registry
from data_ingest.core.source import Window
from data_ingest.sources import _dtcc_common as dtcc
from data_ingest.sources.dtcc_cds_trades import DtccCdsTrades, is_single_name_cds, parse_cds_trades, red_entity

DAY = date(2026, 12, 14)

HEADER = (
    "Dissemination Identifier,Original Dissemination Identifier,Action type,Event type,Event timestamp,Cleared,"
    "Execution Timestamp,Effective Date,Expiration Date,Non-standardized term indicator,Platform identifier,"
    "Notional amount-Leg 1,Notional currency-Leg 1,Fixed rate-Leg 1,Fixed rate-Leg 2,Spread-Leg 1,"
    "Spread notation-Leg 1,Spread-Leg 2,Spread notation-Leg 2,Other payment amount,Other payment type,"
    "Other payment currency,Underlier ID-Leg 1,Underlier ID source-Leg 1,Underlying Asset Name,Package indicator,"
    "Unique Product Identifier,UPI FISN,UPI Underlier Name\n"
)

# Goldman Sachs four times: a spread and an upfront, a coupon and a spread, a
# coupon and an upfront, and an ISIN beside the RED code. A correction in
# euros; a termination with two payments; a one-day trade on a structured
# bond, in basis points, with a floating leg; a default swap under an older
# product name. Then what is not a single-name CDS: a basket, a total return
# swap.
ROWS = """\
6892519867000000201,,NEWT,TRAD,2026-12-14T19:53:40Z,I,2026-12-14T19:53:40Z,2026-12-15,2031-12-20,FALSE,GSBS,"5,000,000+",USD,,,0.00695,3,,,79026.00000,UFRO,USD,3B955H,REDID,The Goldman Sachs Group;Inc.,FALSE,QZ54WNCHKRZM,NA/CDS Corp SN Sr,SR NT
6892276850000000201,,NEWT,TRAD,2026-12-14T19:08:13Z,I,2026-12-14T19:08:13Z,2026-12-15,2031-12-20,FALSE,TPSB,"5,000,000+",USD,0.01,,0.007,3,,,,,,US38141GA468,ISIN,The Goldman Sachs Group;Inc.,FALSE,QZ54WNCHKRZM,NA/CDS Corp SN Sr,SR NT
6963689098000000201,,NEWT,TRAD,2026-12-17T13:39:04Z,N,2026-12-17T13:39:04Z,2026-12-17,2029-12-20,FALSE,BILT,"5,000,000+",USD,0.01,,,,,,86625.04000,UFRO,USD,3B955HAM2,REDID,,FALSE,QZ285FNSFFSG,NA/CDS Corp SN Sr,"THE GOLDMAN SACHS GROUP, INC."
6969234830000000201,,NEWT,TRAD,2026-12-17T21:12:14Z,I,2026-12-17T21:12:13Z,2026-12-18,2031-12-20,FALSE,BILT,"5,000,000+",USD,0.01,,,,,,80540.18600,UFRO,USD,US38141GA468;3B955HAM2,ISIN;REDID,,FALSE,QZ54WNCHKRZM,NA/CDS Corp SN Sr,SR NT
6889000679000000601,6889000299000000801,CORR,,2026-12-10T12:35:22Z,N,2026-12-10T09:16:15Z,2026-12-11,2036-12-20,FALSE,TWJP,"2,000,000",EUR,0.01,,,,,,4461.03544,UFRO,EUR,US05964HBA23,ISIN,US05964HBA23,FALSE,QZ18R7BM4GT8,NA/CDS Corp SN Sr,SR NON PFD CALL FIXED / FIXED NT
6890282721000000101,5611565864000000101,TERM,ETRM,2026-12-14T17:25:22Z,N,2026-09-02T11:09:38Z,2026-09-03,2031-06-20,FALSE,BILT,"1,000,000",EUR,0.05,,,,,,101814.00000;147421.00000,UFRO;UWIN,EUR;EUR,GM95BNSN1,REDID,MOTION BONDCO DESIGNATED ACTIVITY COMPANY,FALSE,QZNQB04W9D8G,NA/CDS Corp SN Sr,Motion Bondco DAC
6894394976000000101,,NEWT,TRAD,2026-12-14T10:42:00Z,N,2026-12-14T10:42:00Z,2026-12-14,2026-12-15,FALSE,XXXX,"5,000,000+",USD,,0.0455,292,4,,,,,,XS2588976410,ISIN,WILLOW NO 2 CAY Series 34 VB DPR 2,FALSE,QZNLDKQK1HFF,NA/CDS Corp SN,MEDIUM TERM NOTES USD S.34/CALL
6892998263000000201,,NEWT,TRAD,2026-12-14T17:28:00Z,N,2026-12-14T17:28:00Z,2026-12-14,2032-03-20,FALSE,BILT,"5,000,000+",USD,0.009,,,,,,,,,549300PFJAUUMMOPU079,LEI,PIMCO GIS Global Bond ESG Fund,FALSE,QZHR0CJBRH4H,CR SWP/SN CDS CORP AUCT,Global Bond ESG Fund
6888987939000000101,2572265234000000201,MODI,TRAD,2026-12-14T15:01:01Z,N,2024-03-25T21:05:42Z,2024-03-07,2027-06-07,FALSE,BILT,"5,000,000+",USD,,,,,,,0.00000,UFRO,USD,,,,FALSE,QZRR0D5S3SHF,NA/CDS Corp Basket,Basket
6892504963000000201,6889220324000000101,MODI,TRAD,2026-12-14T19:52:25Z,N,2026-12-14T16:35:46Z,2025-03-28,2027-11-12,FALSE,XXXX,"210,000",USD,,,0.0135,3,,,,,,US53627NAE13,ISIN,,FALSE,QZQ6P6GWNBK4,CR SWP/SN TRTN CORP CASH,SR NT 144A
"""


def records(text=HEADER + ROWS):
    return list(csv.DictReader(io.StringIO(text)))


def parsed(text=HEADER + ROWS, day=DAY):
    columns = DtccCdsTrades().table.column_names
    return [dict(zip(columns, row)) for row in parse_cds_trades(records(text), day)]


def test_keeps_the_single_name_default_swaps_only():
    assert [r["product"] for r in parsed()] == ["NA/CDS Corp SN Sr"] * 6 + ["NA/CDS Corp SN", "CR SWP/SN CDS CORP AUCT"]


@pytest.mark.parametrize("product, kept", [
    ("NA/CDS Sov SN Sr", True), ("NA/Cr Sw SN CDS Corp Ph", True), ("CR SWP/SN CDS SOV CASH", True),
    ("NA/CDS Sov Idx", False), ("NA/CDS Corp Oth Sr", False), ("CR SWP/OTHR CDS CORP PHYS", False),
    ("NA/Cr Sw SN TRtn Corp Cs", False), ("NA/Cr Sw Oth Oth Corp Cs", False), ("", False),
])
def test_product_names(product, kept):
    assert is_single_name_cds(product) is kept


def test_a_trade_with_its_spread_and_its_upfront():
    row = parsed()[0]
    assert row["dissemination_id"] == "6892519867000000201" and row["original_dissemination_id"] is None
    assert (row["report_date"], row["maturity"], row["effective_date"]) == (DAY, date(2031, 12, 20), date(2026, 12, 15))
    assert row["execution_timestamp"] == datetime(2026, 12, 14, 19, 53, 40, tzinfo=timezone.utc)
    assert (row["spread"], row["spread_notation"]) == (0.00695, "3")
    assert (row["upfront"], row["upfront_currency"]) == (79_026.0, "USD")
    assert (row["notional"], row["currency"], row["notional_capped"]) == (5_000_000.0, "USD", True)
    assert row["coupon"] is None  # this platform does not give it: None, not 0


def test_a_spread_without_an_upfront_and_the_reverse():
    spread, upfront = parsed()[1:3]
    assert (spread["coupon"], spread["spread"], spread["upfront"], spread["upfront_currency"]) == (0.01, 0.007, None, None)
    assert (upfront["coupon"], upfront["spread"], upfront["spread_notation"]) == (0.01, None, None)
    assert upfront["upfront"] == 86_625.04


def test_the_entity_comes_from_the_red_code():
    rows = parsed()
    assert [r["red_entity"] for r in rows[:4]] == ["3B955H", None, "3B955H", "3B955H"]
    # What the ISIN-only row lacks, its `upi` gives.
    assert rows[1]["upi"] == rows[0]["upi"] and rows[1]["underlier_id"] == "US38141GA468"


@pytest.mark.parametrize("ids, kinds, entity", [
    ("3B955H", "REDID", "3B955H"),
    ("4E46A8SN1", "REDID", "4E46A8"),
    ("IGJSJL3JD5P30I6NJZ34;US617446HD43;678B8A", "LEI;ISIN;REDID", "678B8A"),
    ("678B8A;678B8A;678B8A", "REDID", "678B8A"),  # one kind for the whole list
    ("GOOGLE", "SingleOther", None),  # six letters are not a RED code
    ("US38141GA468", "REDID", None),  # an ISIN called one
    ("678B8A;3B955H", "REDID;REDID", None),  # two entities: neither
    ("XS1;XS2;678B8A", "ISIN;REDID", None),  # which one is the code?
    ("", "", None), (None, None, None),
])
def test_red_entity(ids, kinds, entity):
    assert red_entity(ids, kinds) == entity


def test_an_upfront_among_several_payments_and_the_raw_lists():
    row = parsed()[5]
    assert (row["upfront"], row["upfront_currency"]) == (101_814.0, "EUR")
    assert (row["payment_types"], row["payment_amounts"]) == ("UFRO;UWIN", "101814.00000;147421.00000")
    # Two upfronts: neither is the price.
    twice = parsed(HEADER + ROWS.splitlines()[5].replace("UFRO;UWIN", "UFRO;UFRO") + "\n")[0]
    assert twice["upfront"] is None and twice["payment_types"] == "UFRO;UFRO"


def test_a_spread_in_basis_points_keeps_its_unit():
    row = parsed()[6]
    assert (row["spread"], row["spread_notation"], row["coupon"], row["coupon_leg2"]) == (292.0, "4", None, 0.0455)


def test_rows_without_an_identifier_are_dropped():
    line = ROWS.splitlines()[0]
    assert parsed(HEADER + "," + line.split(",", 1)[1] + "\n") == []


def test_a_file_that_lost_a_column_fails_rather_than_storing_rows_without_it():
    text = (HEADER + ROWS).replace("Other payment amount", "Upfront amount")
    with pytest.raises(ValueError, match="2026-12-14 has no column Other payment amount"):
        parsed(text)


def test_an_empty_file_gives_no_row():
    assert parsed(HEADER) == []


def test_runs_every_morning_in_a_dag_of_its_own_over_the_last_week():
    source = registry.get_source("dtcc-cds-trades")
    assert [s.name for s in dict(registry.dag_units())["dtcc-cds-trades"]] == ["dtcc-cds-trades"]
    assert (source.schedule, source.schedule_timezone, source.lookback_days) == ("45 5 * * *", "UTC", 7)
    window = source.default_window()
    assert not window.full and (window.end - window.start).days == 7


def test_fetch_keeps_the_latest_version_and_none_for_what_is_missing(monkeypatch):
    source, asked = DtccCdsTrades(), []
    first = ROWS.splitlines()[0]
    files = {DAY: records(), date(2026, 12, 15): records(HEADER + first.replace("0.00695", "0.0071") + "\n")}

    def fetch_day(day, asset_class):
        asked.append(asset_class)
        return files.get(day)

    monkeypatch.setattr(dtcc, "fetch_day", fetch_day)
    frame = source.fetch(Window(start=date(2026, 12, 13), end=date(2026, 12, 15)))
    assert set(asked) == {dtcc.SEC_CREDITS}
    assert list(frame.columns) == source.table.column_names
    assert len(frame) == 8 and frame["dissemination_id"].is_unique
    again = frame[frame["dissemination_id"] == "6892519867000000201"].iloc[0]
    assert (again["report_date"], again["spread"]) == (date(2026, 12, 15), 0.0071)
    # Missing values are None, never NaN: a NaN reaches Postgres as a value.
    for column in ("spread", "coupon", "upfront"):
        assert frame[column].map(lambda v: v is None or isinstance(v, float) and v == v).all()

    empty = source.fetch(Window(start=date(2026, 12, 25), end=date(2026, 12, 25)))
    assert empty.empty and list(empty.columns) == source.table.column_names


def test_the_file_is_the_one_of_the_securities_regulator(monkeypatch):
    urls = []

    class Reply:
        status_code, content = 403, b"<Error><Code>InvalidObjectState</Code></Error>"

    monkeypatch.setattr(dtcc.requests, "get", lambda url, **_: urls.append(url) or Reply())
    dtcc.download_day.cache_clear()
    assert dtcc.fetch_day(DAY, dtcc.SEC_CREDITS) is None
    dtcc.download_day.cache_clear()
    assert urls[0].endswith("/sec/eod/SEC_CUMULATIVE_CREDITS_2026_12_14.zip")
    assert dtcc.is_archived(DAY, dtcc.SEC_CREDITS)


def test_a_run_in_which_every_file_is_refused_fails(monkeypatch):
    monkeypatch.setattr(dtcc, "fetch_day", lambda day, asset_class: None)
    window = Window(start=DAY, end=date(2026, 12, 18))
    with pytest.raises(RuntimeError, match="no file for any of the 5 past weekday"):
        list(DtccCdsTrades().frames(None, window))


@pytest.mark.network
def test_live_file_has_bank_cds_with_a_price():
    today = datetime.now(timezone.utc).date()
    dtcc.download_day.cache_clear()
    for back in range(2, 10):  # the latest complete weekday
        day = today - timedelta(days=back)
        if day.weekday() < 5 and (rows := dtcc.fetch_day(day, dtcc.SEC_CREDITS)) is not None:
            break
    else:
        pytest.fail("no DTCC credit file in the last ten days")
    columns = DtccCdsTrades().table.column_names
    trades = [dict(zip(columns, row)) for row in parse_cds_trades(rows, day)]
    new = [r for r in trades if r["action_type"] == "NEWT" and r["event_type"] == "TRAD"]
    assert len(new) > 50
    assert sum(r["upfront"] is not None or r["spread"] is not None for r in new) > len(new) / 2
    assert any(r["red_entity"] for r in new)
