"""Quantitative features, computed in code and handed to the model as facts.

Everything here uses only sessions up to and including the price date, so a feature can never
contain information from after the close the signal is measured from. Returns are fractions
(0.012 = +1.2%). A feature that cannot be computed is None rather than a guess.
"""

import math
from dataclasses import asdict, dataclass
from datetime import date, timedelta

import pandas as pd

FEATURE_VERSION = "f2"


@dataclass
class Features:
    ret_1d: float | None
    ret_5d: float | None
    ret_30d: float | None
    rel_spy_5d: float | None
    rel_spy_30d: float | None
    rel_sector_30d: float | None
    sector_etf: str | None
    vol_20d: float | None  # annualised volatility of daily returns
    volume_z: float | None  # last volume vs the previous 20 sessions, in standard deviations
    dist_ma20: float | None  # last close vs its 20-session average
    dist_ma50: float | None
    days_to_earnings: int | None
    days_since_earnings: int | None

    def as_dict(self) -> dict:
        return asdict(self)

    @property
    def momentum_direction(self) -> str | None:
        """The momentum baseline: keep doing what the 30-day relative return did."""
        if self.rel_spy_30d is None or self.rel_spy_30d == 0:
            return None
        return "outperform" if self.rel_spy_30d > 0 else "underperform"


def _dates(series: pd.Series) -> list[date]:
    return [ts.date() if hasattr(ts, "date") else ts for ts in series.index]


def close_on_or_before(series: pd.Series, day: date) -> float | None:
    """The last close dated on or before `day`."""
    values = [v for d, v in zip(_dates(series), series, strict=True) if d <= day]
    return float(values[-1]) if values else None


def window_return(series: pd.Series | None, start: date, end: date) -> float | None:
    """Return between the closes on or before `start` and on or before `end`."""
    if series is None or series.empty:
        return None
    first, last = close_on_or_before(series, start), close_on_or_before(series, end)
    if first is None or last is None or first == 0:
        return None
    return last / first - 1


def _round(value: float | None, digits: int = 4) -> float | None:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    return round(value, digits)


def earnings_distance(dates: list[date], as_of: date) -> tuple[int | None, int | None]:
    """Days until the next and since the last earnings date, from a list of dates."""
    future = [d for d in dates if d > as_of]
    past = [d for d in dates if d <= as_of]
    days_to = (min(future) - as_of).days if future else None
    days_since = (as_of - max(past)).days if past else None
    return days_to, days_since


def compute_features(
    history: pd.DataFrame,
    *,
    spy_closes: pd.Series | None = None,
    sector_closes: pd.Series | None = None,
    sector_etf: str | None = None,
    earnings_dates: list[date] | None = None,
) -> Features:
    """Features as of the last row of `history` (completed sessions only, oldest first)."""
    closes = history["Close"].astype(float)
    dates = _dates(closes)
    last_date, last = dates[-1], float(closes.iloc[-1])

    def sessions_back(n: int) -> tuple[date, float] | None:
        if len(closes) <= n:
            return None
        return dates[-1 - n], float(closes.iloc[-1 - n])

    one, five = sessions_back(1), sessions_back(5)
    ret_1d = last / one[1] - 1 if one else None
    ret_5d = last / five[1] - 1 if five else None
    start_30 = last_date - timedelta(days=30)
    ret_30d = window_return(closes, start_30, last_date) if dates[0] <= start_30 else None

    def relative(own: float | None, bench: pd.Series | None, start: date | None) -> float | None:
        if own is None or start is None:
            return None
        bench_ret = window_return(bench, start, last_date)
        return own - bench_ret if bench_ret is not None else None

    daily = closes.pct_change().dropna()
    vol_20d = float(daily.iloc[-20:].std() * math.sqrt(252)) if len(daily) >= 20 else None

    volume_z = None
    if "Volume" in history and len(history) >= 21:
        previous = history["Volume"].iloc[-21:-1].astype(float)
        std = float(previous.std())
        if std > 0:
            volume_z = (float(history["Volume"].iloc[-1]) - float(previous.mean())) / std

    def dist_ma(n: int) -> float | None:
        if len(closes) < n:
            return None
        return last / float(closes.iloc[-n:].mean()) - 1

    days_to, days_since = earnings_distance(earnings_dates or [], last_date)
    return Features(
        ret_1d=_round(ret_1d),
        ret_5d=_round(ret_5d),
        ret_30d=_round(ret_30d),
        rel_spy_5d=_round(relative(ret_5d, spy_closes, five[0] if five else None)),
        rel_spy_30d=_round(
            relative(ret_30d, spy_closes, start_30 if ret_30d is not None else None)
        ),
        rel_sector_30d=_round(
            relative(ret_30d, sector_closes, start_30 if ret_30d is not None else None)
        ),
        sector_etf=sector_etf,
        vol_20d=_round(vol_20d),
        volume_z=_round(volume_z, 2),
        dist_ma20=_round(dist_ma(20)),
        dist_ma50=_round(dist_ma(50)),
        days_to_earnings=days_to,
        days_since_earnings=days_since,
    )
