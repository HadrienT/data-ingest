"""options-chain-iv on synthetic days: European parity, the discount curve,
OTM selection, flags, and the American branch (quant-modeling WP 31, §4.6)."""

from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest
from synthetic_options import (
    DAY, SPOT, SPY_DIVIDENDS, SPY_SIGMA, SPY_SPOT, RATE, day_inputs, quotes, smile, spx_chain, spy_chain, ttm_to,
)

from data_ingest.core.spec import WriteMode
from data_ingest.sources import options_chain_iv as iv
from data_ingest.sources.options_chain_iv import Flag


@pytest.fixture(scope="module")
def european_day():
    return iv.compute(day_inputs(spx_chain(noisy_expiry=date(2027, 6, 17))))


# ------------------------------------------------------------------ times


def test_valuation_is_the_close_of_the_last_session():
    # Thanksgiving holds the previous session's quotes; the day after closes at 13:00.
    assert iv.valuation_time(date(2026, 11, 26)) == pd.Timestamp("2026-11-25 21:00", tz="UTC")
    assert iv.valuation_time(date(2026, 11, 27)) == pd.Timestamp("2026-11-27 18:00", tz="UTC")


def test_am_settlement_is_a_session_earlier_than_pm():
    am = iv.settlement_time(date(2026, 12, 18), "am")
    pm = iv.settlement_time(date(2026, 12, 18), "pm")
    assert am == pd.Timestamp("2026-12-18 14:30", tz="UTC")
    assert (pm - am) == pd.Timedelta(hours=6, minutes=30)


@pytest.mark.parametrize("session, expiry, days", [
    ("2024-06-03", "2024-06-21", 20),  # Monday to Friday: paid on Tuesday, received on Monday
    ("2024-06-06", "2024-06-07", 3),   # one day to the expiry, three of interest
    ("2024-06-07", "2024-06-21", 14),  # Friday to Friday: both wait for Monday
    ("2024-06-07", "2024-06-10", 1),   # paid on Monday, received on Tuesday
    ("2024-08-30", "2024-09-20", 20),  # paid on Tuesday, after Labor Day
    ("2014-06-19", "2014-06-21", 3),   # a Saturday expiry, received on Monday
    ("2014-06-20", "2014-06-21", 0),   # its Friday: both on Monday
    ("2024-03-27", "2024-03-28", 4),   # Good Friday: paid on Thursday, received on Monday
    ("2024-10-11", "2024-10-18", 6),   # Columbus Day, 14 October: paid on Tuesday, received on Monday
    ("2024-10-11", "2024-10-14", 0),   # the holiday's own expiry: both on Tuesday
    ("2024-10-07", "2024-10-11", 7),   # received on Tuesday the 15th
    ("2024-11-08", "2024-11-15", 6),   # Veterans Day, a Monday: paid on Tuesday, received on Monday
    ("2025-11-10", "2025-11-14", 5),   # Veterans Day, a Tuesday: paid on Wednesday
    ("2018-11-09", "2018-11-16", 6),   # 11 November a Sunday: the banks close on Monday the 12th
    ("2023-11-09", "2023-11-17", 10),  # a Saturday: they open on Friday the 10th
    # Closed exchanges, open payments: each day pays the premium of the day before, and its expiry.
    ("2012-10-26", "2012-11-02", 7),   # Sandy: paid on Monday 29 October, received on Monday
    ("2018-12-04", "2018-12-07", 5),   # mourning: paid on Wednesday the 5th, received on Monday
    ("2018-11-30", "2018-12-04", 2),   # paid on Monday the 3rd, received on the 5th
    ("2025-01-08", "2025-01-10", 4),   # mourning: paid on Thursday the 9th, received on Monday
    ("2025-01-03", "2025-01-08", 3),   # paid on Monday the 6th, received on the 9th
])
def test_an_index_option_is_financed_from_payment_to_payment(session, expiry, days):
    """Calendar days between the business day after the trade and the one after
    the expiry, read off a calendar by hand."""
    got = iv.payment_years(date.fromisoformat(session), date.fromisoformat(expiry))
    assert got * 365.0 == pytest.approx(days, abs=1e-9)


# -------------------------------------------------------------- European


def _paid_spx_chain(day):
    """Noise-free SPXW chains whose premium and exercise are paid a business
    day late, at RATE between the two: Friday, Monday and Wednesday expiries,
    and the AM-settled SPX root of one of the Fridays."""
    frames = []
    for expiry, root, paid in ((date(2027, 1, 15), "SPX", 53), (date(2027, 1, 15), "SPXW", 53),
                               (date(2027, 1, 25), "SPXW", 60), (date(2027, 2, 10), "SPXW", 76),
                               (date(2027, 3, 19), "SPXW", 115), (date(2027, 6, 17), "SPXW", 206)):
        ttm = ttm_to(expiry, iv.SETTLEMENT[root])
        forward, discount = SPOT * np.exp((RATE - 0.011) * ttm), np.exp(-RATE * paid / 365.0)
        frames.append(quotes("^SPX", root, expiry, forward, discount, ttm, np.arange(6400.0, 8000.0, 25.0), noise=0.0))
    return pd.concat(frames, ignore_index=True).assign(date=day)


def test_the_index_discounts_from_payment_to_payment_and_its_vols_keep_their_maturity():
    """#111. DAY is the Wednesday before Thanksgiving: the premium is paid on
    Friday 27 November, a Friday's exercise on the Monday after (15 January's
    on Tuesday the 19th, after Martin Luther King's day). Counted from trade
    to expiry, 15 January would discount over 51 days for 53: 2.6 bp of DF.

    The tolerances are the rounding of the fits: the quotes are exact."""
    rows, day = iv.compute(day_inputs(_paid_spx_chain(DAY)))
    e = day.expiries.set_index(["expiry", "root"])
    paid = {(date(2027, 1, 15), "SPX"): 53, (date(2027, 1, 15), "SPXW"): 53, (date(2027, 1, 25), "SPXW"): 60,
            (date(2027, 2, 10), "SPXW"): 76, (date(2027, 3, 19), "SPXW"): 115, (date(2027, 6, 17), "SPXW"): 206}
    assert set(e.index) == set(paid) and (e["status"] == "accepted").all()
    for key, days in paid.items():
        row = e.loc[key]
        assert row["discount_ttm"] * 365.0 == pytest.approx(days, abs=1e-9)
        assert row["discount"] == pytest.approx(np.exp(-RATE * days / 365.0), rel=1e-7)
        assert row["ttm"] == ttm_to(key[0], iv.SETTLEMENT[key[1]])
        assert row["implied_rate"] == pytest.approx(-np.log(row["discount"]) / row["ttm"], rel=1e-12)
        assert row["forward"] == pytest.approx(SPOT * np.exp((RATE - 0.011) * row["ttm"]), rel=1e-7)
    assert (rows["implied_vol"] - smile(rows["log_moneyness"])).abs().max() < 1e-5
    assert set(rows.groupby(["expiry", "root"])["ttm"].first()) == set(e["ttm"])


@pytest.mark.parametrize("stored", [False, True])
def test_an_etf_reads_the_index_s_curve_between_its_own_payments(stored):
    """#111: 53 days from Friday 27 November 2026 to Tuesday 19 January 2027,
    for DF and for the carry, whether the index chain is the day's or the
    stored one. Its rates are per year of T, 51 days."""
    index, etf = _paid_spx_chain(DAY), spy_chain(expiries=(date(2027, 1, 15),))
    inputs = day_inputs(etf, index_history=index) if stored else day_inputs(pd.concat([index, etf], ignore_index=True))
    _, day = iv.compute(inputs)
    row = day.expiries[day.expiries["ticker"] == "SPY"].iloc[0]
    assert row["discount_source"] == ("parity_history" if stored else "parity")
    assert row["discount_ttm"] == row["carry_ttm"] == 53 / 365.0 and row["ttm"] == ttm_to(date(2027, 1, 15))
    assert row["discount"] == pytest.approx(np.exp(-RATE * 53 / 365.0), rel=1e-7)
    assert row["implied_rate"] == pytest.approx(RATE * 53 / 365.0 / row["ttm"], rel=1e-6)


#: (session, expiry, days discounted, days carried), around each change of the
#: shares' settlement, read off a calendar by hand. Premiums: one business day.
SHARE_DAYS = [
    # Three business days, then two from Tuesday 5 September 2017 (the 4th is Labor Day).
    ("2017-08-24", "2017-09-01", 13, 9),  # premium Fri 25, shares Tue 29 August; delivered Thu 7 September
    ("2017-09-01", "2017-09-05", 2, 0),   # premium Tue 5, shares Thu 7; exercised by the new rule, Thu 7
    ("2017-08-24", "2017-09-08", 18, 14),  # delivered Tue 12
    ("2017-09-05", "2017-09-08", 6, 5),   # premium Wed 6, shares Thu 7, delivered Tue 12
    # Two business days, then one from Tuesday 28 May 2024 (the 27th is Memorial Day).
    ("2024-05-16", "2024-05-24", 12, 9),  # premium Fri 17, shares Mon 20; delivered Wed 29
    ("2024-05-24", "2024-05-28", 1, 0),   # premium Tue 28, shares Wed 29; exercised by the new rule, Wed 29
    ("2024-05-16", "2024-05-31", 17, 14),  # delivered Mon 3 June
    ("2024-05-28", "2024-05-31", 5, 5),   # premium and shares Wed 29, delivered Mon 3 June
    # The banks' holidays: Columbus Day, Monday 14 October 2024; Veterans Day, Friday 11 November 2022.
    ("2024-10-11", "2024-10-18", 6, 6),   # paid on Tuesday, delivered on Monday
    ("2022-10-10", "2022-10-14", 7, 6),   # a session on Columbus Day: premium Tue 11, shares Wed 12, delivered Tue 18
    ("2022-11-09", "2022-11-18", 12, 8),  # premium Thu 10, shares Mon 14, delivered Tue 22
    # Closed exchanges, open payments: 29 and 30 October 2012, 5 December 2018, 9 January 2025.
    ("2012-10-24", "2012-11-02", 13, 9),  # premium Thu 25, shares Mon 29 October (T+3), delivered Wed 7 November
    ("2012-10-25", "2012-11-02", 12, 8),  # premium Fri 26, shares Tue 30
    ("2018-12-03", "2018-12-07", 7, 6),   # premium Tue 4, shares Wed 5 (T+2), delivered Tue 11
    ("2018-12-04", "2018-12-07", 6, 5),   # premium Wed 5, shares Thu 6
    ("2025-01-08", "2025-01-10", 4, 4),   # premium and shares Thu 9 (T+1), delivered Mon 13
    # A Saturday expiry of before 2015: from its Friday, three days, Wednesday.
    ("2014-06-19", "2014-06-21", 5, 1),   # premium Fri 20, shares Tue 24, delivered Wed 25
]


@pytest.mark.parametrize("session, expiry, discounted, carried", SHARE_DAYS)
def test_an_option_on_shares_is_financed_from_payment_to_payment(session, expiry, discounted, carried):
    got = iv.share_payment_years(date.fromisoformat(session), date.fromisoformat(expiry))
    assert np.array(got) * 365.0 == pytest.approx([discounted, carried], abs=1e-9)


@pytest.mark.parametrize("day, expiry, lag", [
    (date(2017, 8, 24), date(2017, 10, 20), 4),   # three days: premium Fri 25, shares Tue 29 August
    (date(2017, 9, 5), date(2017, 10, 20), 1),    # two
    (date(2024, 5, 23), date(2024, 7, 19), 4),    # two, across Memorial Day: Fri 24, Tue 28
    (date(2024, 5, 28), date(2024, 7, 19), 0),    # one
])
def test_an_etf_s_quotes_come_back_under_each_settlement_rule(day, expiry, lag):
    """Quotes of the replication itself, on each side of each change: calls and
    puts on F = S exp(RATE x carried), discounted over the longer interval, no
    dividend. F, the vols and the parity diagnostic come back; the spot
    carried over DF's interval would miss F by up to 5 bp.

    No put is worth exercising early at a zero dividend but for the interest on
    K: the strikes stay under F, and only the calls, which are never exercised
    early, are checked to rounding. The curve is FRED's one flat node."""
    valuation = iv.valuation_time(day)
    ttm = iv.years_between(valuation, iv.settlement_time(expiry, "pm"))
    premium = np.busday_offset(np.datetime64(day), 1, busdaycal=iv._PAYMENTS)
    shares = premium + np.timedelta64(lag, "D")
    delivered = np.busday_offset(np.datetime64(expiry), 2 if day.year == 2017 else 1, busdaycal=iv._PAYMENTS)
    forward = SPY_SPOT * np.exp(RATE * (delivered - shares).astype(int) / 365.0)
    discount = np.exp(-RATE * (delivered - premium).astype(int) / 365.0)
    chain = quotes("SPY", "SPY", expiry, forward, discount, ttm, np.arange(650.0, 790.0, 5.0), noise=0.0).assign(date=day)
    rows, got = iv.compute(day_inputs(chain, day=day, valuation=valuation, dividends={},
                                      fred={"DGS1": (day, 200.0 * np.expm1(RATE / 2.0))}))
    row = got.expiries.iloc[0]
    assert (row["discount_ttm"] - row["carry_ttm"]) * 365.0 == pytest.approx(lag, abs=1e-9)
    assert row["forward"] == pytest.approx(forward, rel=1e-12) and row["discount"] == pytest.approx(discount, rel=1e-12)
    assert row["n_bound_violations"] == 0
    calls = rows[rows["option_type"] == "call"]
    assert len(calls) > 10 and (calls["implied_vol"] - smile(np.log(calls["strike"] / forward))).abs().max() < 1e-6
    # The formula of docs/sources.md, without dividends.
    assert row["forward"] == pytest.approx(row["spot"] / row["discount"] ** (row["carry_ttm"] / row["discount_ttm"]), rel=1e-12)


def test_an_expiry_paid_the_day_its_premium_is_has_no_discount(monkeypatch):
    """Both payments on one day (Friday 11 to Monday 14 October 2024): DF is 1,
    `discount_ttm` 0, and the rows are finite: nothing divides by it."""
    monkeypatch.setattr(iv, "payment_years",
                        lambda session, expiry, real=iv.payment_years: 0.0 if expiry == date(2026, 11, 30) else real(session, expiry))
    expiry = date(2026, 11, 30)
    near = quotes("^SPX", "SPXW", expiry, SPOT, 1.0, ttm_to(expiry), np.arange(6900.0, 7500.0, 25.0), noise=0.0)
    rows, day = iv.compute(day_inputs(pd.concat([_paid_spx_chain(DAY), near], ignore_index=True)))
    row = day.expiries[day.expiries["expiry"] == expiry].iloc[0]
    assert row["status"] == "accepted" and row["discount"] == 1.0 and row["discount_ttm"] == 0.0 == row["implied_rate"]
    assert np.isfinite(rows.loc[rows["expiry"] == expiry, "implied_vol"]).all()


def test_the_fred_fallback_too_is_read_from_payment_to_payment():
    """Two expiries give no parity curve: the index's DF is FRED's rate over
    the years between its payments."""
    chain = _paid_spx_chain(DAY)
    _, day = iv.compute(day_inputs(chain[chain["expiry"].isin([date(2027, 1, 25), date(2027, 2, 10)])],
                                   fred={"DGS1": (DAY, 4.0)}))
    assert set(day.expiries["discount_source"]) == {"fred"}
    expected = np.exp(-2.0 * np.log1p(0.02) * np.array([60, 76]) / 365.0)
    assert day.expiries.sort_values("expiry")["discount"].to_numpy() == pytest.approx(expected, rel=1e-12)


def test_the_curve_comes_from_the_days_european_parity(european_day):
    _, day = european_day
    accepted = day.expiries[(day.expiries["status"] == "accepted")]
    assert (accepted["discount_source"] == "parity").all()
    for row in accepted.itertuples():
        assert row.discount == pytest.approx(np.exp(-RATE * row.ttm), rel=5e-4)
        assert row.forward == pytest.approx(SPOT * np.exp((RATE - 0.011) * row.ttm), rel=2e-4)
    assert {load["curve_source"] for load in day.loads} == {"parity"}


def test_european_vols_recover_thesmile(european_day):
    quotes, _ = european_day
    clean = quotes[(quotes["flags"] & int(Flag.EXPIRY_REJECTED | Flag.IV_FAILED)) == 0]
    assert (clean["exercise"] == "european").all() and (clean["early_exercise_premium"] == 0).all()
    error = (clean["implied_vol"] - smile(clean["log_moneyness"])).abs()
    # The quotes are noisy within 30 % of a half-spread: so is the vol, by
    # that much over vega, on top of the forward's own error.
    noise = 0.3 * (clean["ask"] - clean["bid"]) / 2.0 / clean["vega"]
    assert (error <= noise + 0.001).all()


def test_one_side_per_strike_the_otm_one_and_both_near_the_money(european_day):
    quotes, _ = european_day
    used = quotes[(quotes["flags"] & int(Flag.NOT_OTM)) == 0]
    assert (used.loc[used["strike"] < used["forward"], "option_type"] == "put").all()
    assert (used.loc[used["strike"] >= used["forward"], "option_type"] == "call").all()
    diagnostic = quotes[(quotes["flags"] & int(Flag.NOT_OTM)) != 0]
    assert len(diagnostic) > 0
    assert (diagnostic["log_moneyness"].abs() < iv.BOTH_SIDES_BAND).all()
    assert not quotes.duplicated(["expiry", "root", "option_type", "strike"]).any()


def test_a_noisy_expiry_is_rejected_and_its_quotes_flagged(european_day):
    quotes, day = european_day
    noisy = day.expiries[day.expiries["expiry"] == date(2027, 6, 17)].iloc[0]
    assert noisy["status"] == "rejected" and noisy["rejection_reason"] == "parity_dispersion"
    flags = quotes.loc[quotes["expiry"] == date(2027, 6, 17), "flags"]
    assert ((flags & int(Flag.EXPIRY_REJECTED)) != 0).all()


def test_a_very_wide_spread_expiry_is_rejected_and_gives_no_node():
    """#85: ^SPX 2030-12-20 on 2026-12-15, a parity dispersion of 37 points
    against a half-band of 500. The dispersion rule, relative to the
    spread, accepts it; its forward is known to 7 % only."""
    expiry = date(2030, 12, 20)
    ttm = ttm_to(expiry, "am")
    forward, discount = SPOT * np.exp((RATE - 0.011) * ttm), np.exp(-RATE * ttm)

    def wide(half_points):
        far = quotes("^SPX", "SPX", expiry, forward, discount, ttm, np.arange(7800.0, 9000.0, 100.0), noise=0.0)
        mid = (far["bid"] + far["ask"]) / 2.0
        return far.assign(bid=mid - half_points / 2.0, ask=mid + half_points / 2.0)

    def day_of(half_points):
        rows, day = iv.compute(day_inputs(pd.concat([spx_chain(), wide(half_points)], ignore_index=True)))
        return rows[rows["expiry"] == expiry], day.expiries[day.expiries["expiry"] == expiry].iloc[0], day

    rows, row, day = day_of(500.0)
    assert row["parity_dispersion"] < row["parity_half_band"]
    assert row["status"] == "rejected" and row["rejection_reason"] == "wide_parity_band"
    assert ((rows["flags"] & int(Flag.EXPIRY_REJECTED)) != 0).all()
    others = day.expiries[(day.expiries["expiry"] != expiry) & (day.expiries["root"] == "SPX")]
    assert (others["status"] == "accepted").all()
    # Beyond the last node the curve is flat in the years it discounts over:
    # the wide expiry is not a node.
    last = others.sort_values("ttm").iloc[-1]
    zero, last_zero = (-np.log(x["discount"]) / x["discount_ttm"] for x in (row, last))
    assert zero == pytest.approx(last_zero, abs=1e-6)
    # At 1 % of the forward it is kept.
    assert day_of(0.01 * forward * discount)[1]["status"] == "accepted"


def test_an_unknown_root_is_rejected_withoutquotes(european_day):
    quotes, day = european_day
    unknown = day.expiries[day.expiries["root"] == "SPXZ"].iloc[0]
    assert unknown["rejection_reason"] == "unknown_root"
    assert (quotes["root"] != "SPXZ").all()


def test_spxo_settles_in_the_morning_like_spx():
    """#130: Cboe's AM-settled weeklies, next to the SPXW expiry of their date:
    the same forward and discount, 6.5 hours less to live."""
    expiry = date(2027, 1, 20)
    strikes = np.arange(5800.0, 8600.0, 25.0)

    def expiry_of(root, settlement, seed):
        ttm = ttm_to(expiry, settlement)
        return quotes("^SPX", root, expiry, SPOT * np.exp((RATE - 0.011) * ttm), np.exp(-RATE * ttm), ttm, strikes, seed=seed)

    chain = pd.concat([spx_chain(), expiry_of("SPXO", "am", 20), expiry_of("SPXW", "pm", 21)], ignore_index=True)
    rows, day = iv.compute(day_inputs(chain))
    both = day.expiries[day.expiries["expiry"] == expiry].set_index("root")
    spxo, spxw = both.loc["SPXO"], both.loc["SPXW"]
    assert spxo["status"] == spxw["status"] == "accepted"
    assert spxo["ttm"] == pytest.approx(ttm_to(expiry, "am"), rel=1e-12)
    assert (spxw["ttm"] - spxo["ttm"]) * 365.0 * 24.0 == pytest.approx(6.5, abs=1e-9)
    assert spxo["discount_ttm"] == spxw["discount_ttm"] and spxo["discount"] == spxw["discount"]
    kept = rows[(rows["root"] == "SPXO") & (rows["log_moneyness"].abs() < 0.1)]
    assert len(kept) and (kept["implied_vol"] - smile(kept["log_moneyness"])).abs().max() < 0.002


@pytest.mark.parametrize("session, before", [
    ("2024-07-03", "2024-07-03"),  # reads Tuesday's: Wednesday's SOFR came out on Friday the 5th (#131)
    ("2024-07-05", "2024-07-05"),
    ("2026-10-12", "2026-10-09"),  # Columbus Day: Friday's comes out on Tuesday
    ("2026-10-13", "2026-10-13"),
    ("2026-11-11", "2026-11-10"),  # Veterans Day: Tuesday's comes out on Thursday
])
def test_a_rate_is_read_from_the_business_day_after_its_date(session, before):
    assert iv.published_before(date.fromisoformat(session)) == date.fromisoformat(before)


# --------------------------------------------------------------- American


@pytest.fixture(scope="module")
def american_day():
    chain = pd.concat([spx_chain(), spy_chain()], ignore_index=True)
    return iv.compute(day_inputs(chain))


def test_american_vols_are_deamericanized_back_to_sigma(american_day):
    quotes, day = american_day
    spy = quotes[quotes["ticker"] == "SPY"]
    assert (spy["exercise"] == "american").all() and (spy["forward_source"] == "carry").all()
    assert spy["implied_vol"].notna().mean() > 0.95
    priced = spy[spy["implied_vol"].notna() & (spy["log_moneyness"].abs() < 0.25)]
    # The DF comes from the SPX curve, not the exact RATE: a little slack.
    assert (priced["implied_vol"] - SPY_SIGMA).abs().max() < 0.002
    assert (priced.loc[priced["option_type"] == "put", "early_exercise_premium"] > 0).any()
    expiries = day.expiries[day.expiries["ticker"] == "SPY"]
    assert (expiries["status"] == "accepted").all()
    assert expiries["carry_forward_gap"].abs().max() < 0.5


@pytest.mark.parametrize("moved", [-0.0025, 0.0025])
def test_a_spot_that_moved_since_the_close_is_the_expirys_gap_not_its_pairs_defect(moved):
    """#117: quotes that agree with each other, of a moment when SPY was 25 bp
    from its stored close, several half-bands. The one pair whose call is off
    is the only one flagged."""
    short = date(2026, 12, 4)  # before the ex-date: the bounds are at their tightest
    chain = spy_chain(expiries=(short, date(2027, 6, 17)))
    broken = (chain["strike"] == 720.0) & (chain["option_type"] == "call") & (chain["expiry"] == short)
    chain.loc[broken, ["bid", "ask"]] += 5.0
    close = SPY_SPOT / (1.0 + moved)
    rows, day = iv.compute(day_inputs(pd.concat([spx_chain(), chain], ignore_index=True), closes={"^GSPC": SPOT, "SPY": close}))
    spy = day.expiries[day.expiries["ticker"] == "SPY"].set_index("expiry")
    assert (spy["status"] == "accepted").all()
    assert (spy["carry_forward_gap"].abs() > 3.0 * spy["parity_half_band"]).all()
    assert (np.sign(spy["carry_forward_gap"]) == np.sign(moved)).all()
    flagged = rows[(rows["ticker"] == "SPY") & (rows["flags"] & int(Flag.PARITY_OUTLIER) != 0)]
    assert set(zip(flagged["expiry"], flagged["strike"])) == {(short, 720.0)}
    assert spy["n_bound_violations"].to_dict() == {short: 1, date(2027, 6, 17): 0}
    # At the close, as until version 9, the near pairs of the short expiry fail.
    row = spy.loc[short]
    at_close, _ = iv.carry_of("SPY", day_inputs(chain), close, row["implied_rate"], short)
    _, before = iv._american_bounds(iv._groups(chain[chain["expiry"] == short])[0].quotes(), at_close, row["discount"], row["ttm"])
    assert before > 5
    implied = iv._at_implied_spot(at_close, row["ttm"], row["parity_forward"])
    assert implied.spot == pytest.approx(SPY_SPOT, rel=3e-4) and implied.forward(row["ttm"]) == pytest.approx(row["parity_forward"], rel=1e-12)


def test_the_stored_dividends_reproduce_the_american_forwards(american_day):
    """#41: F(T) = (S - PV(dividends <= T)) / DF(T), the PV at the expiry's
    own rate, from the stored schedule alone. Shares and premiums are paid on
    the same day in 2026, so DF's exponent is 1."""
    _, day = american_day
    spy = day.expiries[day.expiries["ticker"] == "SPY"]
    schedule = day.dividends[day.dividends["ticker"] == "SPY"]
    assert len(schedule) > 0 and schedule["projected"].all()
    assert schedule["ex_date"].max() <= spy.loc[spy["status"] == "accepted", "expiry"].max()
    assert schedule["ex_date"].is_unique and (schedule["method_version"] == iv.AMERICAN_METHOD_VERSION).all()
    for row in spy.itertuples():
        paid = schedule[schedule["ttm"] <= row.ttm]
        assert (paid["ex_date"] <= row.expiry).all() and (schedule.drop(paid.index)["ex_date"] > row.expiry).all()
        pv = float((paid["amount"] * np.exp(-row.implied_rate * paid["ttm"])).sum())
        assert row.forward == pytest.approx((row.spot - pv) / row.discount, rel=1e-12)
    load = next(load for load in day.loads if load["ticker"] == "SPY")
    assert load["dividend_source"] == "discrete" and load["dividend_count"] == len(schedule)


@pytest.mark.parametrize("branch", ["discrete", "yield"])
def test_the_forward_is_carried_over_the_shares_years_with_dividends_too(branch):
    """#111, Thursday 23 May 2024: DF over 59 days, from Friday 24 May to
    Monday 22 July, the spot over 55, from Tuesday 28 May. The formula of
    docs/sources.md gives F from the stored rows, with cash dividends and
    with a yield."""
    day, expiry = date(2024, 5, 23), date(2024, 7, 19)
    valuation = iv.valuation_time(day)
    ttm = iv.years_between(valuation, iv.settlement_time(expiry, "pm"))
    history = SPY_DIVIDENDS.assign(ex_date=[d - timedelta(days=917) for d in SPY_DIVIDENDS["ex_date"]])
    source = dict(dividends={"SPY": history}) if branch == "discrete" else dict(dividends={}, yields={"SPY": (day, 0.011)})
    chain = quotes("SPY", "SPY", expiry, SPY_SPOT + 3.0, 0.993, ttm, np.arange(650.0, 790.0, 5.0), spread=0.05, noise=0.0).assign(date=day)
    _, got = iv.compute(day_inputs(chain, day=day, valuation=valuation, **source))
    row = got.expiries.iloc[0]
    assert (row["discount_ttm"] * 365.0, row["carry_ttm"] * 365.0) == pytest.approx((59, 55), abs=1e-9)
    if branch == "discrete":
        paid = got.dividends
        assert len(paid) == 1
        numerator = row["spot"] - float((paid["amount"] * np.exp(-row["implied_rate"] * paid["ttm"])).sum())
    else:
        numerator = row["spot"] * np.exp(-0.011 * ttm)
    assert row["forward"] == pytest.approx(numerator / row["discount"] ** (55 / 59), rel=1e-12)
    # The yield implied over T holds, beside the dividends, the interest DF counts and F does not.
    # The curve slopes, and its rate is read at 59 days where T is 57.
    assert row["ttm"] * 365.0 == pytest.approx(57, abs=1e-9)
    interest = -np.log(row["discount"]) * 4 / 59
    held = 0.011 * ttm if branch == "yield" else np.log(row["spot"] / numerator)
    assert row["implied_yield"] * ttm == pytest.approx(held + interest, rel=1e-9)
    # Four days of interest at some 4.5 %: 5 bp of forward, were it carried over DF's years.
    assert row["forward"] < numerator / row["discount"] * (1 - 4e-4)


def test_parity_and_yield_forwards_store_no_dividends(american_day):
    _, day = american_day
    assert set(day.dividends["ticker"]) == {"SPY"}
    assert next(load for load in day.loads if load["ticker"] == "^SPX")["dividend_source"] is None
    chain = spy_chain(expiries=(date(2027, 1, 15),))
    _, by_yield = iv.compute(day_inputs(chain, dividends={}, yields={"SPY": (DAY, 0.011)}))
    assert by_yield.dividends.empty
    assert by_yield.loads[0]["dividend_source"] == "yield" and by_yield.loads[0]["dividend_count"] == 0


def test_without_a_european_chain_the_curve_falls_back_to_fred():
    quotes, day = iv.compute(day_inputs(spy_chain(expiries=(date(2027, 1, 15),))))
    assert {load["curve_source"] for load in day.loads} == {"fred"}
    assert ((quotes["flags"] & int(Flag.RATE_FALLBACK)) != 0).all()
    assert (day.expiries["discount_source"] == "fred").all()


def test_without_its_own_index_chain_a_day_takes_the_sessions_stored_one():
    """#93: the curve comes from chain_history's index chains of the session,
    by the same fits as the snapshot's own, and is no fallback rate."""
    spy = spy_chain(expiries=(date(2027, 1, 15),))
    spx = spx_chain()
    quotes, day = iv.compute(day_inputs(spy, index_history=spx))
    _, own = iv.compute(day_inputs(pd.concat([spx, spy], ignore_index=True)))
    assert {load["curve_source"] for load in day.loads} == {"parity_history"}
    assert {load["curve_date"] for load in day.loads} == {DAY}
    assert (day.expiries["discount_source"] == "parity_history").all()
    assert ((quotes["flags"] & int(Flag.RATE_FALLBACK)) == 0).all()
    of_spy = own.expiries[own.expiries["ticker"] == "SPY"]
    assert list(day.expiries["discount"]) == list(of_spy["discount"])
    # It only gives the curve: ^SPX itself is not computed from it.
    assert [load["ticker"] for load in day.loads] == ["SPY"] and set(day.expiries["ticker"]) == {"SPY"}


def test_the_days_own_index_chain_comes_before_the_stored_one():
    _, day = iv.compute(day_inputs(spx_chain(), index_history=spx_chain().assign(bid=1.0, ask=1.1)))
    assert {load["curve_source"] for load in day.loads} == {"parity"}


def test_a_stored_index_chain_without_a_curve_leaves_the_fred_fallback():
    quotes, day = iv.compute(day_inputs(
        spy_chain(expiries=(date(2027, 1, 15),)), index_history=spx_chain().assign(bid=0.0, ask=0.0)))
    assert {load["curve_source"] for load in day.loads} == {"fred"}
    assert ((quotes["flags"] & int(Flag.RATE_FALLBACK)) != 0).all()


def test_a_ticker_that_keeps_no_quote_is_not_registered():
    """#36: a chain whose quotes are all one-sided (Yahoo's index options
    after the CBOE close) keeps nothing. It must not be registered as an
    empty load, which consumers would take as authoritative."""
    spx = spx_chain()
    spx[["bid", "ask"]] = 0.0
    quotes, day = iv.compute(day_inputs(pd.concat([spx, spy_chain(expiries=(date(2027, 1, 15),))], ignore_index=True)))
    assert day.unusable == ["^SPX"]
    assert [load["ticker"] for load in day.loads] == ["SPY"]
    assert set(quotes["ticker"]) == {"SPY"}
    assert {load["curve_source"] for load in day.loads} == {"fred"}
    spx_expiries = day.expiries[day.expiries["ticker"] == "^SPX"]
    assert set(spx_expiries["rejection_reason"]) == {"too_few_pairs", "unknown_root"}


def test_a_day_without_any_curve_leaves_every_ticker_unusable():
    spx = spx_chain()
    spx[["bid", "ask"]] = 0.0
    _, day = iv.compute(day_inputs(spx, fred={}))
    assert day.loads == [] and day.unusable == ["^SPX"]


def test_an_american_ticker_without_a_close_is_rejected():
    _, day = iv.compute(day_inputs(spy_chain(expiries=(date(2027, 1, 15),)), closes={}))
    assert day.expiries.iloc[0]["rejection_reason"] == "no_spot"


# ---------------------------------------------------------- quote flags


def test_quote_flags():
    expiry = date(2027, 1, 15)
    ttm = ttm_to(expiry)
    exp = iv._Expiry(ttm, 100.0, 0.99, "european", "parity", 0, np.array([110.0]))
    group = pd.DataFrame({
        "date": DAY, "ticker": "X", "expiry": expiry, "root": "X",
        "option_type": ["call", "call", "call", "call", "put"],
        "strike": [105.0, 110.0, 120.0, 150.0, 90.0],
        "bid": [2.0, 1.0, 0.0, 0.01, 1.0],
        "ask": [2.1, 1.1, 0.3, 0.02, 2.5],
    })
    [raw] = iv._groups(group, np.array([False, True, False, False, False]))
    rows = iv.quote_rows(raw, exp)
    rows = dict(zip(rows["strike"], rows["flags"]))
    assert rows[105.0] == 0
    assert rows[110.0] == Flag.STALE | Flag.PARITY_OUTLIER
    assert rows[120.0] & Flag.NO_BID and rows[120.0] & Flag.WIDE_SPREAD
    assert rows[150.0] & Flag.BELOW_TWO_TICKS
    assert rows[90.0] & Flag.WIDE_SPREAD


def test_tick_sizes():
    assert list(iv.tick_size("SPXW", np.array([1.0, 5.0]))) == [0.05, 0.10]
    assert list(iv.tick_size("XSP", np.array([1.0, 5.0]))) == [0.01, 0.01]
    assert list(iv.tick_size("AAPL", np.array([1.0, 5.0]))) == [0.01, 0.05]


# ------------------------------------------------------------- dividends


def _history(*rows):
    return pd.DataFrame({"ex_date": [date.fromisoformat(d) for d, _ in rows], "amount": [a for _, a in rows]})


#: SPY's and QQQ's dividends (prices.dividends), QQQ's 2023 special included.
SPY_TWO_YEARS = _history(
    ("2024-12-20", 1.966), ("2025-03-21", 1.696), ("2025-06-20", 1.761), ("2025-09-19", 1.831),
    ("2025-12-19", 1.993), ("2026-03-20", 1.797), ("2026-06-18", 1.904), ("2026-09-18", 1.889))
QQQ_SPECIAL = _history(
    ("2022-03-21", 0.434), ("2022-06-21", 0.527), ("2022-09-19", 0.519), ("2022-12-19", 0.655),
    ("2023-03-20", 0.472), ("2023-06-20", 0.504), ("2023-09-18", 0.536), ("2023-12-18", 0.808),
    ("2023-12-27", 0.216))


def test_a_regular_payer_repeats_its_last_year_grown():
    """#87: the December seasonal and the growth, on SPY's own ex-dates (its
    June one a Thursday both years: the Friday is Juneteenth's holiday)."""
    schedule = iv.dividend_schedule(SPY_TWO_YEARS, date(2026, 12, 14), date(2028, 12, 15))
    growth = (1.993 + 1.797 + 1.904 + 1.889) / (1.966 + 1.696 + 1.761 + 1.831)
    assert all(d.projected for d in schedule)
    assert [d.ex_date for d in schedule[:5]] == [
        date(2026, 12, 18), date(2027, 3, 19), date(2027, 6, 17), date(2027, 9, 17), date(2027, 12, 17)]
    assert [d.amount for d in schedule[:5]] == pytest.approx(
        [1.993 * growth, 1.797 * growth, 1.904 * growth, 1.889 * growth, 1.993 * growth ** 2])
    assert schedule[-1].ex_date == date(2028, 12, 15) and len(schedule) == 9
    assert schedule[0].amount > 1.08 * schedule[1].amount


def test_an_extra_payment_is_not_projected():
    valuation = date(2024, 1, 10)
    schedule = iv.dividend_schedule(QQQ_SPECIAL, valuation, date(2024, 12, 31))
    assert schedule == iv.dividend_schedule(QQQ_SPECIAL.iloc[:-1], valuation, date(2024, 12, 31))
    assert len(schedule) == 4 and schedule[-1].amount == max(d.amount for d in schedule)
    # A special larger than the regular ones, between two of them (Costco's
    # 15 $ of 2023-12-27).
    costco = _history(("2023-02-02", 0.9), ("2023-05-04", 1.02), ("2023-08-31", 1.02), ("2023-11-02", 1.02),
                      ("2023-12-27", 15.0), ("2024-02-01", 1.02), ("2024-05-09", 1.16))
    assert {d.amount for d in iv.dividend_schedule(costco, date(2024, 6, 1), date(2025, 6, 1))} == {1.16}


@pytest.mark.parametrize("amounts, level", [
    ([1.0] * 7 + [0.5], 0.5),                          # cut on the last payment
    ([1.0] * 4 + [0.5] * 4, 0.5),                      # cut a year ago
    ([0.01] * 4 + [0.01, 0.25, 0.25, 0.25], 0.25),     # NVDA's raise of 2026
])
def test_a_change_of_level_is_repeated_flat_not_extrapolated(amounts, level):
    history = SPY_TWO_YEARS.assign(amount=amounts)
    schedule = iv.dividend_schedule(history, date(2026, 12, 14), date(2028, 12, 15))
    assert len(schedule) >= 8 and {d.amount for d in schedule} == {level}


def test_a_gap_in_the_history_or_too_few_dividends_repeat_the_last_amount():
    for history in (SPY_TWO_YEARS.drop(index=3), SPY_TWO_YEARS.iloc[1:]):  # a missing quarter; seven payments
        schedule = iv.dividend_schedule(history.reset_index(drop=True), date(2026, 12, 14), date(2027, 12, 17))
        assert {d.amount for d in schedule} == {1.889}


def test_dividends_project_the_last_amount_at_the_last_frequency():
    projected = iv.project_dividends(SPY_DIVIDENDS, DAY, date(2027, 6, 30))
    assert [a for _, a in projected] == [1.89, 1.89, 1.89]
    assert projected[0][0] == date(2026, 9, 18) + timedelta(days=91)


def test_known_future_dividends_are_kept_and_projection_follows_them():
    history = pd.concat([SPY_DIVIDENDS, pd.DataFrame({"ex_date": [date(2026, 12, 18)], "amount": [2.05]})])
    projected = iv.project_dividends(history.reset_index(drop=True), DAY, date(2027, 3, 31))
    assert projected[0] == (date(2026, 12, 18), 2.05)
    assert projected[1][1] == 2.05


def test_the_schedule_tells_announced_from_projected_dividends():
    history = pd.concat([SPY_DIVIDENDS, pd.DataFrame({"ex_date": [date(2026, 12, 18)], "amount": [2.05]})])
    schedule = iv.dividend_schedule(history.reset_index(drop=True), DAY, date(2027, 6, 30))
    assert schedule[0] == iv.Dividend(date(2026, 12, 18), 2.05, projected=False)
    assert all(d.projected and d.amount == 2.05 for d in schedule[1:]) and len(schedule) == 3


def test_a_dividend_on_an_expiry_date_is_within_that_expiry():
    """Its ex-date opens before the 16:00 settlement, across a daylight
    saving change too (DAY is in EST, 2027-06-18 in EDT)."""
    valuation = iv.valuation_time(DAY)
    for expiry in (date(2026, 12, 18), date(2027, 6, 18)):
        assert iv.dividend_time(valuation, expiry) < ttm_to(expiry)
        assert iv.dividend_time(valuation, expiry + timedelta(days=1)) > ttm_to(expiry)


def test_a_ticker_that_stopped_paying_projects_nothing():
    old = pd.DataFrame({"ex_date": [date(2023, 3, 1), date(2023, 6, 1)], "amount": [0.5, 0.5]})
    assert iv.project_dividends(old, DAY, date(2027, 12, 31)) == []
    assert iv.project_dividends(None, DAY, date(2027, 12, 31)) == []


# ------------------------------------------------------------- the source


def test_the_source_is_computed_after_its_inputs():
    source = iv.OptionsChainIV()
    assert "options-chain-snapshot" in source.inputs
    assert source.write_mode is WriteMode.SNAPSHOT
    assert tuple(source.table.snapshot_key) == ("ticker", "date")
    with pytest.raises(TypeError):
        source.fetch(None)


def test_flag_bits_are_stable():
    """Part of the contract in docs/sources.md: a bit never changes meaning."""
    assert {f.name: f.value for f in Flag} == {
        "NO_BID": 1, "WIDE_SPREAD": 2, "BELOW_TWO_TICKS": 4, "STALE": 8, "PARITY_OUTLIER": 16,
        "EXPIRY_REJECTED": 32, "IV_FAILED": 64, "NOT_OTM": 128, "SHORT_MATURITY": 256, "RATE_FALLBACK": 512,
        "SPOT_MISMATCH": 1024, "OFF_GRID_STRIKE": 2048,
    }


# ------------------------------------------------- holidays and spot (#54)


def _short_spx_chain(level=SPOT):
    """SPX's SPXW root on three expiries within a month, at an index of
    `level` (the stored close stays SPOT)."""
    frames = []
    for i, expiry in enumerate((date(2026, 12, 4), date(2026, 12, 11), date(2026, 12, 18))):
        ttm = ttm_to(expiry)
        forward, discount = level * np.exp((RATE - 0.011) * ttm), np.exp(-RATE * ttm)
        strikes = np.arange(round(forward * 0.9, -1), forward * 1.1, 10.0)
        frames.append(quotes("^SPX", "SPXW", expiry, forward, discount, ttm, strikes, seed=10 + i))
    return pd.concat(frames, ignore_index=True)


def test_index_chains_whose_forwards_are_not_the_close_are_unusable():
    # The quotes put the index 70 bp above the stored close (2026-11-26).
    chain = pd.concat([_short_spx_chain(SPOT * np.exp(0.007)), spy_chain(expiries=(date(2027, 1, 15),))],
                      ignore_index=True)
    quotes, day = iv.compute(day_inputs(chain))
    assert day.unusable == ["^SPX"] and day.withheld == {}
    assert set(quotes["ticker"]) == {"SPY"}
    spx = day.expiries[day.expiries["ticker"] == "^SPX"]
    assert set(spx["rejection_reason"]) == {"spot_mismatch"} and (spx["n_quotes"] == 0).all()


def test_the_history_keeps_and_flags_a_chain_of_another_moment():
    """#113: the same chain, as the history computes it. Its forward and its
    vols are the chain's own: moving the stored close changes none."""
    chain = _short_spx_chain(SPOT * np.exp(0.007))
    kept, day = iv.compute(day_inputs(chain, keep_spot_mismatch=True))
    at_its_own_close, _ = iv.compute(day_inputs(chain, closes={"^GSPC": SPOT * np.exp(0.007)}))
    assert day.unusable == [] and set(day.expiries["status"]) == {"accepted"}
    assert day.loads[0]["spot_gap_bp"] == pytest.approx(70.0, abs=6.0)
    assert ((kept["flags"] & int(Flag.SPOT_MISMATCH)) != 0).all()
    pd.testing.assert_frame_equal(kept.assign(flags=kept["flags"] & ~int(Flag.SPOT_MISMATCH)), at_its_own_close)


def test_the_history_flags_nothing_within_the_limit():
    quotes, day = iv.compute(day_inputs(_short_spx_chain(), keep_spot_mismatch=True))
    assert ((quotes["flags"] & int(Flag.SPOT_MISMATCH)) == 0).all()
    assert abs(day.loads[0]["spot_gap_bp"]) < 10.0


def test_index_chains_at_the_close_pass_the_spot_check():
    quotes, day = iv.compute(day_inputs(_short_spx_chain()))
    assert day.unusable == [] and [load["ticker"] for load in day.loads] == ["^SPX"]
    assert iv.spot_gap_bp(day.expiries.to_dict("records")) == pytest.approx(-0.011 * 14 / 365 * 1e4, abs=3)


def test_a_holiday_snapshot_withholds_the_index_chains_not_the_etfs():
    holiday = date(2026, 11, 26)  # Thanksgiving: the quotes are said to be 11-25's.
    chain = pd.concat([_short_spx_chain(), spy_chain(expiries=(date(2027, 1, 15),))], ignore_index=True)
    chain["date"] = holiday
    quotes, day = iv.compute(day_inputs(chain, day=holiday, valuation=iv.valuation_time(holiday)))
    assert day.withheld == {"^SPX": "non_session_day"} and day.unusable == []
    assert [load["ticker"] for load in day.loads] == ["SPY"] and set(quotes["ticker"]) == {"SPY"}
    # The index chains give the curve nothing: with no stored chain of the
    # session (index_history), it falls back to FRED.
    assert {load["curve_source"] for load in day.loads} == {"fred"}
    spx = day.expiries[day.expiries["ticker"] == "^SPX"]
    assert set(spx["rejection_reason"]) == {"non_session_day"}
