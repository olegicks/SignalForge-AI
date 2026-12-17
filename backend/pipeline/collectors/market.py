"""Benchmark prices and earnings dates for the features, fetched once per day per symbol.

Both are best effort: a failure returns None, the feature is left out, and the signal is
still produced. Caching by (symbol, day) means a run, or an orchestrator calling the scoring
endpoint once per ticker, downloads SPY and each sector ETF only once.
"""

import logging
from datetime import date
from functools import lru_cache

import pandas as pd
import yfinance as yf

from pipeline.collectors.prices import completed_sessions, fetch_history

logger = logging.getLogger(__name__)

BENCHMARK = "SPY"


@lru_cache(maxsize=64)
def _closes(symbol: str, as_of: date) -> pd.Series | None:
    try:
        return completed_sessions(fetch_history(symbol), as_of)["Close"]
    except Exception as exc:
        logger.warning("benchmark %s unavailable: %s", symbol, exc)
        return None


def benchmark_closes(symbol: str | None, as_of: date) -> pd.Series | None:
    """Daily closes of `symbol` for sessions before `as_of`, or None."""
    return _closes(symbol, as_of) if symbol else None


@lru_cache(maxsize=128)
def earnings_dates(ticker: str, as_of: date) -> tuple[date, ...]:
    """Recent and upcoming earnings dates from yfinance; empty if unavailable."""
    try:
        frame = yf.Ticker(ticker).get_earnings_dates(limit=8)
        if frame is None or frame.empty:
            return ()
        return tuple(sorted({ts.date() for ts in frame.index}))
    except Exception as exc:
        logger.info("earnings dates unavailable for %s: %s", ticker, exc)
        return ()
