"""The symbol an S&P 500 member had on a day, for a ticker of the membership.

The membership's base file writes a stay of before 2019 under the last symbol
the company had, often the one of its bankruptcy (LEHMQ, MTLQQ). A source that
lists the symbols of the time (the revisions of Wikipedia's article, the
filings of those years) has the company under another one (LEH, GM).
"""

from __future__ import annotations

from datetime import date
from typing import Dict, List, Optional, Tuple

#: ticker of the membership -> [(the symbol then, the first revision of the
#: article with the next one)], None for a symbol that was never replaced in
#: the article. Read in the article itself: one symbol gives way to the other
#: on the same company.
FORMER: Dict[str, List[Tuple[str, Optional[str]]]] = {
    "AABA": [("YHOO", None)],
    "ABKFQ": [("ABK", None)],
    "ANDV": [("TSO", "2017-08-02")],
    "ANRZQ": [("ANR", None)],
    "ANTM": [("WLP", "2014-12-06")],
    "AON": [("AOC", "2009-12-31")],
    "APTV": [("DLPH", "2017-12-08")],
    "ARNC": [("AA", "2016-11-01")],
    "ATGE": [("DV", None)],
    "BEAM": [("FO", "2011-11-22")],
    "BHGE": [("BHI", "2017-07-06")],
    "BKNG": [("PCLN", "2018-02-28")],
    "BTUUQ": [("BTU", None)],
    "CBRE": [("CBG", "2018-03-22")],
    "CCTYQ": [("CC", None)],
    "CITGQ": [("CIT", None)],
    "CPRI": [("KORS", "2019-01-03")],
    "DXC": [("CSC", "2017-04-03")],
    "EA": [("ERTS", "2011-12-20")],
    "EKDKQ": [("EK", None)],
    "ES": [("NU", "2015-02-20")],
    "FMCC": [("FRE", None)],
    "FNMA": [("FNM", None)],
    # News Corporation until it became 21st Century Fox.
    "FOXA": [("NWS-A", "2009-01-02"), ("NWSA", "2013-07-08")],
    "FTR": [("CZN", "2008-08-08")],
    "GHC": [("WPO", "2013-12-09")],
    # Google's class A was GOOG until its class C took the symbol.
    "GOOGL": [("GOOG", "2014-04-03")],
    "HSH": [("SLE", None)],
    "IAC": [("IACI", None)],
    "JAVA": [("SUNW", "2007-09-11")],
    "JEF": [("LUK", "2018-05-28")],
    "JOY": [("JOYG", "2011-12-14")],
    "KATE": [("LIZ", None)],
    "KDP": [("DPS", "2018-07-03")],
    "L": [("LTR", "2008-08-08")],
    "LB": [("LTD", "2013-12-09")],
    "LDOS": [("SAI", "2013-10-08")],
    "LEHMQ": [("LEH", None)],
    "M": [("FD", "2007-07-24")],
    "MDLZ": [("KFT", "2012-10-03")],
    "MSCI": [("MXB", "2010-07-12")],
    "MSI": [("MOT", "2011-03-09")],
    "MTLQQ": [("GM", None)],
    "MWW": [("MNST", "2009-01-02")],
    "NEE": [("FPL", "2010-07-11")],
    "RSHCQ": [("RSH", None)],
    "SPGI": [("MHP", "2013-05-15"), ("MHFI", "2016-05-03")],
    "SUNEQ": [("WFR", None)],
    "TGNA": [("GCI", "2015-06-29")],
    "TMUS": [("PCS", "2013-05-01")],
    "TPR": [("COH", "2017-10-31")],
    "TT": [("ASD", "2007-11-29")],
    "UAA": [("UA", "2016-08-16"), ("UA-C", "2016-12-07")],
    "VIAV": [("JDSU", None)],
    # Washington Mutual was WM until it failed, and Waste Management after.
    "WAMUQ": [("WM", None)],
    "WBA": [("WAG", "2015-01-03")],
    "WELL": [("HCN", "2018-02-28")],
    "WFM": [("WFMI", "2011-05-25")],
    "WM": [("WMI", "2009-08-11")],
    "WYND": [("WYN", None)],
    "ZBH": [("ZMH", "2015-06-29")],
}


def symbol_on(ticker: str, day: date) -> str:
    """The symbol in use on `day` for a ticker of the membership."""
    for symbol, until in FORMER.get(ticker, ()):
        if until is None or day < date.fromisoformat(until):
            return symbol
    return ticker
