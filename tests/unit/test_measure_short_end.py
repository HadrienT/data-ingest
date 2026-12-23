"""scripts/measure_short_end.py (#111): each cause of a wrong short rate, put
alone into a synthetic chain or a synthetic set of discount factors, gives the
signature the study looks for."""

import importlib.util
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from data_ingest.options import parity

_PATH = Path(__file__).resolve().parents[2] / "scripts" / "measure_short_end.py"
_spec = importlib.util.spec_from_file_location("measure_short_end", _PATH)
study = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(study)

FORWARD, RATE = 5000.0, 0.045


def chain(ttm, near=0.0, itm=0.0, seed=None):
    """Quotes on the parity line at a known rate, the way SPXW is quoted: the
    in-the-money leg 6 points wide beyond 2 % of the money. `near`: by how much
    the index had moved when the strikes within 2 % were quoted. `itm`: added to
    the mid of every in-the-money leg. `seed`: independent errors of 0.05."""
    rng = np.random.default_rng(seed)
    discount, rows = np.exp(-RATE * ttm), []
    for strike in np.arange(4500.0, 5300.0, 5.0):
        k = np.log(strike / FORWARD)
        value = discount * (FORWARD - strike) + (near if abs(k) < 0.02 else 0.0)
        otm = 60.0 * np.exp(-abs(k) / 0.03)
        call, put = max(value, 0.0) + otm, max(-value, 0.0) + otm
        call, put = (call + itm, put) if strike < FORWARD else (call, put + itm)
        wide, tight = (6.0 if abs(k) > 0.02 else 1.2), 1.0
        for side, mid, width in (("call", call, wide if strike < FORWARD else tight),
                                 ("put", put, tight if strike < FORWARD else wide)):
            mid += rng.normal(0.0, 0.05) if seed is not None else 0.0
            half = min(width / 2.0, 0.9 * mid)
            rows.append({"option_type": side, "strike": strike, "bid": mid - half, "ask": mid + half})
    return pd.DataFrame(rows)


def error_bp(fit, ttm):
    return -(np.log(fit.discount) + RATE * ttm) * 1e4


@pytest.mark.parametrize("days", [7, 20, 60])
def test_the_fit_gives_back_the_rate_of_exact_quotes(days):
    ttm = days / 365.0
    assert error_bp(parity.fit(chain(ttm)), ttm) == pytest.approx(0.0, abs=1e-6)


def test_an_error_shared_by_the_strikes_is_worth_the_same_on_the_discount_at_every_maturity():
    """So its weight on the rate is 1 / T: a few cents are points of rate at a week."""
    errors = {days: error_bp(parity.fit(chain(days / 365.0, itm=0.10)), days / 365.0) for days in (7, 60)}
    assert errors[7] == pytest.approx(errors[60], rel=0.05)
    assert abs(errors[7]) > 2.0
    assert abs(errors[7]) / (7 / 365.0) > 100.0  # bp of rate


def test_the_standard_error_does_not_see_a_shared_error():
    ttm = 20 / 365.0
    z = {name: [error_bp(fit, ttm) / (fit.discount_se / fit.discount * 1e4)
                for fit in (parity.fit(chain(ttm, seed=seed, **moved)) for seed in range(40))]
         for name, moved in (("independent", {}), ("shared", {"itm": 0.10}))}
    # One within the sampling error of 40 draws (11 %) and the fit's own robust weights.
    assert np.sqrt(np.mean(np.square(z["independent"]))) == pytest.approx(1.0, abs=0.35)
    assert np.sqrt(np.mean(np.square(z["shared"]))) > 2.0


def test_wings_tells_an_index_that_moved_from_in_the_money_mids_too_high():
    ttm, discount = 20 / 365.0, np.exp(-RATE * 20 / 365.0)
    moved = study.wings(chain(ttm, near=0.5), discount)
    assert moved["level"] == pytest.approx(-1.0, abs=0.02) and moved["tilt"] == pytest.approx(0.0, abs=0.02)
    skewed = study.wings(chain(ttm, itm=0.5), discount)
    assert skewed["tilt"] == pytest.approx(-1.0, abs=0.05) and skewed["level"] == pytest.approx(0.0, abs=0.05)
    # A level of its own for the far strikes takes the first error out of the discount.
    assert abs(moved["today"]) > 1.0 and moved["own level"] == pytest.approx(0.0, abs=1e-6)


HOLIDAYS = study.exchange_holidays("2024-01-01", "2025-12-31")


@pytest.mark.parametrize("session, expiry, extra", [
    ("2024-06-03", "2024-06-21", 2),   # Monday to Friday: paid Tuesday, received Monday
    ("2024-06-06", "2024-06-07", 2),   # one day to expiry, three days of interest
    ("2024-06-07", "2024-06-21", 0),   # Friday to Friday: both legs wait for Monday
    ("2024-06-07", "2024-06-10", -2),  # Friday to Monday: paid Monday, received Tuesday
    ("2024-08-29", "2024-09-20", 2),
    ("2024-08-30", "2024-09-20", -1),  # paid on Tuesday, after Labor Day
])
def test_settlement_days(session, expiry, extra):
    got = study.settlement_days(pd.Series([pd.Timestamp(session)]), pd.Series([pd.Timestamp(expiry)]), HOLIDAYS)
    assert list(got) == [extra]


def expiries(lag, spread=0.004, slope=0.0, shared=0.0, sessions=160, seed=0, own=1.0):
    """The rows of `prepare` for sessions whose zero rate is the overnight rate
    plus `spread` plus `slope` T, counted from payment to payment (`lag`) or
    from trade to expiry, every node of a session off by the same error (sd
    `shared`, bp of DF) and by one of its own (sd `own`)."""
    rng = np.random.default_rng(seed)
    days = study.iv._NYSE.valid_days("2024-01-02", "2024-12-31").tz_localize(None)
    fridays = pd.date_range("2024-01-05", "2026-01-30", freq="W-FRI")
    rows = []
    for session in days[:sessions]:
        off = rng.normal(0.0, shared) if shared else 0.0
        for expiry in fridays[(fridays > session) & (fridays < session + pd.Timedelta(days=380))]:
            rows.append((session, expiry, "SPXW", off + rng.normal(0.0, own)))
    f = pd.DataFrame(rows, columns=["date", "expiry", "root", "off"])
    f["ttm"] = (f["expiry"] - f["date"]).dt.days / 365.0
    f["paid"] = f["ttm"] + study.settlement_days(f["date"], f["expiry"], HOLIDAYS) / 365.0
    t = f["paid"] if lag else f["ttm"]
    f["y"] = (0.05 + spread + slope * t) * t * 1e4 + f["off"]
    f["free_discount"] = np.exp(-f["y"] / 1e4)
    f["free_discount_se"], f["discount_source"] = 1e-4 * f["free_discount"], "parity"
    f["parity_dispersion"], f["parity_half_band"], f["forward"], f["discount"] = 0.2, 2.0, FORWARD, f["free_discount"]
    f["implied_rate"] = f["y"] / 1e4 / f["ttm"]
    fred = pd.DataFrame({"series_id": "SOFR", "date": pd.bdate_range("2023-12-01", "2025-01-31"),
                         "value": 36000.0 * np.expm1(0.05 / 365.0)})
    return study.prepare(f.drop(columns=["y", "off", "paid"]), fred)


@pytest.mark.parametrize("lag, coefficient", [(True, 1.0), (False, 0.0)])
def test_settlement_finds_how_the_discounting_is_counted(lag, coefficient):
    # No spread over the overnight rate: the extra days earn the box rate, so a
    # spread s makes the coefficient 1 + s / r.
    found = study.settlement(expiries(lag, spread=0.0))
    assert found["coefficient"] == pytest.approx(coefficient, abs=4 * found["standard error"])
    assert found["standard error"] < 0.1


def test_the_overnight_rate_is_the_one_published_before_the_session():
    fred = pd.DataFrame({"series_id": ["EFFR", "EFFR", "SOFR", "SOFR"], "value": [1.0, 9.0, 2.0, 3.0],
                         "date": pd.to_datetime(["2018-03-29", "2018-04-03", "2018-04-03", "2018-04-04"])})
    got = study.overnight(fred, pd.Series(pd.to_datetime(["2018-04-03", "2018-04-04", "2018-04-05"])))
    assert got == pytest.approx(np.log1p(np.array([1.0, 2.0, 3.0]) / 36000.0) * 365.0)


def test_the_line_is_not_pulled_towards_the_overnight_rate():
    """Exact discount factors 40 bp above the overnight rate, rising: the line
    gives them back; the anchor does not."""
    e = expiries(True, spread=0.004, slope=0.006, sessions=1)
    e["y"] = (e["overnight"] + 0.004 + 0.006 * e["paid_ttm"]) * e["paid_ttm"] * 1e4
    got = study.curves(e, "paid_ttm")
    assert got["line"] == pytest.approx(e["y"].to_numpy(), abs=1e-6)
    near = (e["days"] < 60).to_numpy()
    assert (got["strict+anchor"][near] < e["y"][near]).all()


def test_the_neighbours_target_is_the_session_s_own_when_rates_do_not_move():
    e = expiries(True, spread=0.0, own=0.0, sessions=30)
    target = study.neighbours(e)
    assert len(target) > 500 and target["target"].to_numpy() == pytest.approx(target["y"].to_numpy(), abs=1e-6)


def test_remedies_rank_the_curves_on_quotes_they_have_not_seen():
    """The error a session's nodes share moves today's curve, not the target:
    the strict node and the line gain, the anchor is quiet and biased."""
    c = study.with_curves(expiries(True, shared=6.0))
    table = study.remedies(study.neighbours(c))
    today, line_, anchor = (table.loc[n] for n in ("today", "line, paid", "strict+anchor, paid"))
    assert line_["less today's"] < -4 * line_["(se)"]
    assert abs(line_["bias"]) < 4 * line_["(se) "]
    assert anchor["bias"] < -4 * anchor["(se) "]
    own = study.own_error(study.neighbours(c))
    assert own["line, paid"] < 0.7 * own["today"]
    quiet = study.noise(c)
    assert quiet["strict+anchor, paid"] < quiet["line, paid"] < quiet["today"]
    assert today["less today's"] == 0.0


def test_the_other_vendor_s_target_is_its_parity_of_the_same_expiry():
    c = study.with_curves(expiries(True, shared=6.0, sessions=60))
    other = expiries(True, sessions=60, seed=1)
    target = study.same_session(c, other)
    assert len(target) == len(c)
    found = target.merge(other[study.KEY + ["y"]], on=study.KEY, suffixes=("", "_other"))
    assert (found["target"] == found["y_other"]).all()
    table = study.remedies(target)
    assert table.loc["line, paid", "less today's"] < -4 * table.loc["line, paid", "(se)"]


def test_two_expiries_of_a_session_share_the_session_s_error():
    errors = study.realised_errors(expiries(True, shared=6.0))
    # 6^2 / (6^2 + 1): the reference spread's own noise moves it by a few hundredths.
    assert study.shared_in_session(errors) == pytest.approx(36.0 / 37.0, abs=0.05)
    table = study.precision(errors)
    assert (table["realised / stated"] > 3.0).all()


def test_size_reads_the_rate_below_the_first_node():
    found = study.size(expiries(True, shared=6.0))
    # Independent from one session to the next: the changes are correlated at -1/2.
    assert found["autocorrelation of the changes"] == pytest.approx(-0.5, abs=0.2)
    assert found["variance of 20-day changes over 20 x daily"] < 0.15
    assert found["overnight rate, median |change|"] == pytest.approx(0.0, abs=1e-9)


def test_quotes_reads_one_chain_at_a_time():
    session, expiry = pd.Timestamp("2024-06-03"), pd.Timestamp("2024-06-21")
    ttm = 18 / 365.0
    errors = pd.DataFrame({"date": [session], "expiry": [expiry], "root": ["SPXW"], "days": [18.0],
                           "y": [RATE * ttm * 1e4], "error": [0.0]})
    asked = []

    def read(query):
        asked.append(query)
        return chain(ttm, near=0.5).assign(expiry=date(2024, 6, 21), root="SPXW")
    found = study.quotes(read, "thetadata", errors, 1)
    assert len(asked) == 1 and "date = '2024-06-03'" in asked[0]
    assert found["level"].iloc[0] == pytest.approx(-1.0, abs=0.02)
