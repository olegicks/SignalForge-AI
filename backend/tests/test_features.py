from datetime import date

import pandas as pd
import pytest

from pipeline.features import (
    compute_features,
    earnings_distance,
    window_return,
)


def history(closes: list[float], volumes: list[float] | None = None) -> pd.DataFrame:
    index = pd.bdate_range("2026-06-01", periods=len(closes), tz="America/New_York")
    return pd.DataFrame({"Close": closes, "Volume": volumes or [1000.0] * len(closes)}, index=index)


def series(values: list[float]) -> pd.Series:
    index = pd.bdate_range("2026-06-01", periods=len(values), tz="America/New_York")
    return pd.Series(values, index=index)


def test_returns_and_relative_returns() -> None:
    # 60 sessions: flat at 100, then +10% on the last day.
    stock = history([100.0] * 59 + [110.0])
    spy = series([400.0] * 59 + [404.0])  # SPY +1% over the same days
    f = compute_features(stock, spy_closes=spy, sector_closes=spy, sector_etf="XLK")

    assert f.ret_1d == pytest.approx(0.10)
    assert f.ret_5d == pytest.approx(0.10)
    assert f.ret_30d == pytest.approx(0.10)
    assert f.rel_spy_5d == pytest.approx(0.09)
    assert f.rel_spy_30d == pytest.approx(0.09)
    assert f.rel_sector_30d == pytest.approx(0.09)
    assert f.sector_etf == "XLK"
    assert f.momentum_direction == "outperform"


def test_moving_averages_volatility_and_volume() -> None:
    closes = [100.0 + (i % 2) for i in range(60)]  # alternating 100/101
    volumes = [1000.0 + (i % 3) * 10 for i in range(59)] + [2000.0]
    f = compute_features(history(closes, volumes))

    assert f.dist_ma20 == pytest.approx(101 / 100.5 - 1, abs=1e-4)
    assert f.vol_20d is not None and f.vol_20d > 0
    assert f.volume_z is not None and f.volume_z > 10  # a huge volume spike
    assert f.rel_spy_30d is None  # no benchmark given: missing, not invented


def test_short_history_leaves_features_missing() -> None:
    f = compute_features(history([10.0, 11.0]))
    assert f.ret_1d == pytest.approx(0.10)
    assert (f.ret_5d, f.ret_30d, f.vol_20d, f.volume_z, f.dist_ma50) == (None,) * 5
    assert f.momentum_direction is None


def test_features_use_only_sessions_up_to_the_last_row() -> None:
    """The caller passes completed sessions only; nothing after them may leak in."""
    stock = history([100.0] * 40)
    spy_with_future = pd.concat(
        [
            series([400.0] * 40),
            pd.Series([999.0], index=[pd.Timestamp("2026-12-31", tz="America/New_York")]),
        ]
    )
    f = compute_features(stock, spy_closes=spy_with_future)
    assert f.rel_spy_30d == pytest.approx(0.0)


def test_window_return_uses_last_close_on_or_before_each_date() -> None:
    s = series([10.0, 11.0, 12.0])  # Mon 1 Jun, Tue 2 Jun, Wed 3 Jun
    assert window_return(s, date(2026, 5, 31), date(2026, 6, 3)) is None  # no close before start
    assert window_return(s, date(2026, 6, 1), date(2026, 6, 7)) == pytest.approx(0.2)


def test_earnings_distance() -> None:
    dates = [date(2026, 10, 28), date(2027, 1, 27)]
    assert earnings_distance(dates, date(2026, 11, 2)) == (86, 5)
    assert earnings_distance([], date(2026, 11, 2)) == (None, None)
