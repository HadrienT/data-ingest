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


def test_wings_fits_each_band_and_weight_it_names():
    """An error put on some strikes, or strikes taken away, reach only the fits
    that use them; other spreads, all but the equal weights."""
    ttm, discount = 20 / 365.0, np.exp(-RATE * 20 / 365.0)

    def fits(moved, wide=1.0, within=1.0):
        quotes = chain(ttm)
        quotes = quotes[np.abs(np.log(quotes["strike"] / FORWARD)) < within]
        k = np.abs(np.log(quotes["strike"] / FORWARD))
        off = moved(quotes, k) * (quotes["option_type"] == "call")
        half = (quotes["ask"] - quotes["bid"]) / 2.0 * np.where(k > 0.02, wide, 1.0)
        mid = (quotes["ask"] + quotes["bid"]) / 2.0 + off
        return study.wings(quotes.assign(bid=mid - half, ask=mid + half), discount)
    beyond_3 = fits(lambda q, k: 0.2 * ((k > 0.03) & (q["strike"] < FORWARD)))
    assert beyond_3["3 % band"] == pytest.approx(0.0, abs=1e-6) and abs(beyond_3["today"]) > 1.0

    def curved(quotes, k):
        return 0.02 * (quotes["strike"] - FORWARD) ** 2 / 1e4
    full, cut, narrow = fits(curved), fits(curved, within=0.10), fits(curved, wide=0.3)
    assert cut["today"] == pytest.approx(full["today"], abs=1e-9) and abs(cut["20 % band"] - full["20 % band"]) > 0.05
    assert narrow["equal weights"] == pytest.approx(full["equal weights"], abs=1e-9)
    assert abs(narrow["today"] - full["today"]) > 0.05


HOLIDAYS = study.iv._PAYMENTS.holidays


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


FRED = pd.DataFrame({"series_id": "SOFR", "date": pd.bdate_range("2023-12-01", "2025-01-31"),
                     "value": 36000.0 * np.expm1(0.05 / 365.0)})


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
    f["method_version"] = 7
    return study.prepare(f.drop(columns=["y", "off", "paid"]), FRED)


@pytest.mark.parametrize("lag, coefficient", [(True, 1.0), (False, 0.0)])
def test_settlement_finds_how_the_discounting_is_counted(lag, coefficient):
    # No spread over the overnight rate: the extra days earn the box rate, so a
    # spread s makes the coefficient 1 + s / r.
    found = study.settlement(expiries(lag, spread=0.0))
    assert found["coefficient"] == pytest.approx(coefficient, abs=4 * found["standard error"])
    assert found["standard error"] < 0.1


def test_the_standard_errors_count_sessions_not_expiries():
    """The same observations, each four times in its session, say no more: an
    error computed as if they were independent would be half as large."""
    x, sessions = pd.Series(np.random.default_rng(0).normal(size=50)), pd.Series(range(50))
    four = [pd.concat([v] * 4, ignore_index=True) for v in (x, sessions)]
    assert study.clustered_mean(*four) == pytest.approx(study.clustered_mean(x, sessions))
    e = expiries(True, spread=0.0, shared=3.0, sessions=60)
    once, repeated = (study.settlement(rows) for rows in (e, pd.concat([e] * 4, ignore_index=True)))
    assert repeated["coefficient"] == pytest.approx(once["coefficient"], rel=1e-6)
    assert repeated["standard error"] == pytest.approx(once["standard error"], rel=1e-6)


def test_the_missing_curves_are_counted_out():
    mean, _ = study.clustered_mean(pd.Series([1.0, np.nan, 3.0]), pd.Series([0, 0, 1]))
    assert mean == 2.0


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


def test_the_line_gives_little_weight_to_a_node_known_badly():
    """Ten nodes 20 bp of DF too high, which their standard error says."""
    e = expiries(True, sessions=1, own=0.0)
    bad = e.index[5:15]
    e.loc[bad, "y"], e.loc[bad, "se"] = e.loc[bad, "y"] + 20.0, 200.0
    truth = 0.054 * e["paid_ttm"].to_numpy() * 1e4
    assert study.curves(e, "paid_ttm")["line"] == pytest.approx(truth, abs=0.1)


def test_a_node_too_dispersed_or_too_wide_is_not_used():
    e = expiries(True, sessions=1)
    e["parity_dispersion"] = np.where(e.index % 3 == 1, 1.5, 0.2)  # over half of the half-band, 2.0
    e.loc[e.index % 3 == 2, ["parity_half_band", "parity_dispersion"]] = (
        1.01 * study.iv.MAX_RELATIVE_HALF_BAND * FORWARD, 0.2)
    assert study.prepare(e, FRED)["usable"].tolist() == [i % 3 == 0 for i in e.index]


@pytest.mark.parametrize("paid, curve, other", [(False, "today", "today, paid"), (True, "today, paid", "today")])
def test_the_stored_curve_is_the_one_of_its_version(paid, curve, other):
    """Before version 8, "today"; since, "today, paid": the other is rebuilt."""
    e = expiries(True, sessions=2)
    e["stored"], e["stored_paid"] = 1000.0 + np.arange(len(e)), paid
    kept = study.with_curves(e)
    assert len(kept) > 5 and (kept[curve] == kept["stored"]).all() and (kept[other] < 900.0).all()


@pytest.mark.parametrize("version, column", [(7, "ttm"), (8, "paid_ttm")])
def test_the_stored_rate_is_read_with_the_day_count_of_its_version(version, column):
    f = pd.DataFrame({"date": ["2024-06-06"], "expiry": ["2024-06-14"], "root": ["SPXW"], "ttm": [8 / 365.0], "forward": [FORWARD],
                      "discount": [0.999], "discount_source": ["parity"], "free_discount": [0.999], "free_discount_se": [1e-4],
                      "parity_dispersion": [0.2], "parity_half_band": [2.0], "method_version": [version]})
    e = study.prepare(f, FRED).iloc[0]
    assert e["paid_ttm"] * 365.0 == pytest.approx(10.0) and bool(e["stored_paid"]) == (version == 8)
    assert e["stored_rate"] == pytest.approx(-np.log(0.999) / e[column])


def test_noise_reads_each_curve_with_its_own_day_count():
    """A constant rate has no noise, although the lag changes with the weekday."""
    c = study.with_curves(expiries(True, sessions=60))
    for name in study.CURVES:
        c[name], c[f"{name}, paid"] = 500.0 * c["ttm"], 500.0 * c["paid_ttm"]
    assert study.noise(c).to_numpy() == pytest.approx(0.0, abs=1e-9)


def test_the_neighbours_target_is_the_session_s_own_when_rates_do_not_move():
    e = expiries(True, spread=0.0, own=0.0, sessions=30)
    target = study.neighbours(e)
    assert len(target) > 500 and target["target"].to_numpy() == pytest.approx(target["y"].to_numpy(), abs=1e-6)


def test_the_neighbours_are_one_week_away_on_each_side_with_the_same_lag():
    """A box rate 40 bp above the overnight rate earns seven days of spread
    between a session and its target, not six or eight: the Friday before Labor
    Day, whose lag is a day shorter, has no target the week before or after."""
    e = expiries(True, spread=0.004, own=0.0, sessions=180)
    target = study.neighbours(e)
    days = (target["target"] - target["y"]) / 40.0 * 365.0
    assert days.to_numpy() == pytest.approx(-target["shift"].to_numpy(), abs=1e-6)
    assert set(target["shift"]) == {-7, 7}
    assert pd.Timestamp("2024-08-30") in set(e["date"]) and pd.Timestamp("2024-08-30") not in set(target["date"])


def test_own_error_is_the_curve_s_error_as_a_rate():
    """A curve 30 bp of rate too high, targets with errors of their own twice as
    large as the curve's on DF, independent before and after: 30 comes back."""
    rng = np.random.default_rng(1)
    sessions = pd.bdate_range("2024-01-01", periods=630)
    t = pd.DataFrame({"date": np.repeat(sessions, 4), "root": "SPXW", "paid_ttm": np.tile([16, 21, 25, 30], 630) / 365.0})
    t["days"] = t["paid_ttm"] * 365.0 - 2.0
    t["expiry"] = t["date"] + pd.to_timedelta(t["days"], unit="D")
    for name in study.NAMES:
        t[name] = 30.0 * t["paid_ttm"]
    sides = [t.assign(shift=shift, target=rng.normal(0.0, 3.0, len(t))) for shift in (-7, 7)]
    found = study.own_error(pd.concat(sides, ignore_index=True)).loc["today"]
    # 2,520 products of sd about 3 x 3 / T^2: 0.2 bp2 of DF, 3 bp of rate; twice that.
    assert found["own error"] == pytest.approx(30.0, abs=6.0)
    assert found["5 %"] < 30.0 < found["95 %"] and found["95 %"] - found["5 %"] < 20.0
    # An error that lasts a month, 0 or 40 bp in turn, counts for one draw a month:
    # 30 months give 800 bp2 with a standard error of 146, one session a draw 32.
    lasting = pd.concat([side.assign(target=0.0, today=(np.arange(len(t)) // 84 % 2) * 40.0 * t["paid_ttm"])
                         for side in sides], ignore_index=True)
    month = study.own_error(lasting).loc["today"]
    assert month["95 %"] - month["5 %"] == pytest.approx(2 * 1.645 * 146.0 / (2 * np.sqrt(800.0)), rel=0.2)
    # A curve missing on half of the rows is measured on the others.
    missing = pd.concat([side.assign(target=0.0, today=t["today"].where(np.arange(len(t)) % 2 == 0)) for side in sides],
                        ignore_index=True)
    assert study.own_error(missing).loc["today"].to_numpy() == pytest.approx(30.0)
    exact = pd.concat([side.assign(target=0.0) for side in sides], ignore_index=True)
    assert study.own_error(exact).loc["today"].to_numpy() == pytest.approx(30.0)


def test_the_simpler_rules_are_today_s_code_with_one_constant_changed(monkeypatch):
    e = expiries(True, shared=6.0, sessions=1)
    e["se"] = 3.0  # bp of DF: 10 bp of rate at 110 days
    got = study.curves(e, "paid_ttm")

    def rerun(name, value):
        with monkeypatch.context() as changed:
            changed.setattr(study.rates, name, value)
            return study.curves(e, "paid_ttm")["today"]
    assert got["10 bp"] == pytest.approx(rerun("NODE_MAX_RATE_SE", 0.0010), abs=1e-9)
    assert got["90 days"] == pytest.approx(rerun("NODE_MIN_TTM", 90 / 365.0), abs=1e-9)
    assert abs(got["10 bp"] - got["today"]).max() > 0.01 and abs(got["90 days"] - got["10 bp"]).max() > 0.01
    # One rate for every expiry, that of the nodes when they agree.
    flat = expiries(True, sessions=1, own=0.0)
    assert study.curves(flat, "paid_ttm")["mean"] == pytest.approx(0.054 * flat["paid_ttm"].to_numpy() * 1e4)
    # An error of 10 bp of DF on the first node, 1 / T on its rate, 1 / T^2 less weight.
    flat.loc[0, "y"] += 10.0
    t = flat.loc[flat["paid_ttm"] < 0.5, "paid_ttm"].to_numpy()
    assert (study.curves(flat, "paid_ttm")["mean"] / flat["paid_ttm"] / 1e4 - 0.054).to_numpy() == pytest.approx(
        1e-3 * t[0] / (t ** 2).sum())


def test_a_rule_that_leaves_a_session_without_a_curve_says_so():
    c = study.with_curves(expiries(True, shared=6.0, sessions=60))
    c.loc[c["date"] < c["date"].median(), "10 bp"] = np.nan
    table = study.remedies(study.neighbours(c))
    assert 30.0 < table.loc["10 bp", "covered"] < 70.0 and table.loc["today", "covered"] == 100.0
    assert np.isfinite(table.loc["10 bp", "less today's"])
    assert table.loc["line, paid", "less line, paid's"] == 0.0 == table.loc["today, paid", "less today, paid's"]
    assert table.loc["line, paid", "less today, paid's"] == pytest.approx(
        table.loc["line, paid", "less today's"] - table.loc["today, paid", "less today's"])


def test_remedies_rank_the_curves_on_quotes_they_have_not_seen():
    """The error a session's nodes share moves today's curve, not the target:
    the strict node and the line gain, the anchor is quiet and biased."""
    c = study.with_curves(expiries(True, shared=6.0))
    table = study.remedies(study.neighbours(c))
    today, line_, anchor = (table.loc[n] for n in ("today", "line, paid", "strict+anchor, paid"))
    assert line_["less today's"] < -4 * line_["(se)"]
    assert abs(line_["bias"]) < 4 * line_["(se) "]
    assert anchor["bias"] < -4 * anchor["(se) "]
    own = study.own_error(study.neighbours(c))["own error"]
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


def test_the_report_against_another_vendor_reads_that_vendor(capsys):
    """The other vendor's discount factors are 20 bp off and its errors its own:
    every curve is 20 bp low against it, and the two do not move together."""
    own, other = expiries(True, sessions=60), expiries(True, sessions=60, seed=1)
    other["free_discount"] *= np.exp(-20.0 / 1e4)

    def read(query):
        if "fred_series" in query:
            return FRED.copy()
        return (own if "source = 'optionsdx'" in query else other).copy()
    study.report(read, "optionsdx", against="thetadata")
    printed = capsys.readouterr().out.split("remedies against thetadata's quotes")[1]
    row = next(row for row in printed.splitlines() if row.startswith("line, paid"))
    bias = float(row.split()[-3])  # then its standard error and the share covered
    assert bias == pytest.approx(-20.0, abs=1.0)
    assert abs(float(printed.split("errors on one expiry: ")[1].split()[0])) < 0.3


def test_two_expiries_of_a_session_share_the_session_s_error():
    errors = study.realised_errors(expiries(True, shared=6.0))
    # 6^2 / (6^2 + 1): the reference spread's own noise moves it by a few hundredths.
    assert study.shared_in_session(errors) == pytest.approx(36.0 / 37.0, abs=0.05)
    table = study.precision(errors)
    assert (table["realised / stated"] > 3.0).all()


def test_exact_quotes_have_no_realised_error():
    """Whatever the lag: the reference is counted from payment to payment."""
    errors = study.realised_errors(expiries(True, spread=0.004, own=0.0, sessions=60))
    assert len(errors) > 300 and errors["error"].to_numpy() == pytest.approx(0.0, abs=1e-6)


def test_precision_gives_the_error_as_a_rate():
    """Errors of 20 bp of rate either way, stated at 5 bp of DF."""
    paid = np.tile([16.0, 18.0, 20.0], 40) / 365.0
    sign = np.repeat([-1.0, 1.0], 60)
    errors = pd.DataFrame({"days": 17.0, "paid_ttm": paid, "se": 0.5, "error": 20.0 * sign * paid})
    row = study.precision(errors).iloc[0]
    assert row["as a rate (bp)"] == pytest.approx(1.4826 * 20.0)
    assert row["realised / stated"] == pytest.approx(row["realised sd (bp of DF)"] / 0.5)


def test_size_reads_the_rate_below_the_first_node():
    found = study.size(expiries(True, shared=6.0))
    # Independent from one session to the next: the changes are correlated at -1/2.
    assert found["autocorrelation of the changes"] == pytest.approx(-0.5, abs=0.2)
    assert found["variance of 20-day changes over 20 x daily"] < 0.15
    assert found["overnight rate, median |change|"] == pytest.approx(0.0, abs=1e-9)
    e = expiries(True, sessions=5, own=0.0)
    e["stored_rate"] = 0.055 + 0.005 * e["date"].rank(method="dense") % 0.01  # 50 bp up, 50 down
    steps = study.size(e)
    assert steps["median |change|"] == pytest.approx(50.0) and steps["share above 100 bp (%)"] == 0.0
    assert steps["gap to overnight, mean"] > 0.0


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
