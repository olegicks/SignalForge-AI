from dataclasses import dataclass
from datetime import date

import pytest

from app.stats import Outcome, horizon_stats, independent_windows, is_hit, wilson_interval


@pytest.mark.parametrize(
    ("signal", "ret", "expected"),
    [
        ("bullish", 0.02, True),
        ("bullish", -0.01, False),
        ("bullish", 0.0, False),
        ("bearish", -0.03, True),
        ("bearish", 0.01, False),
        ("neutral", 0.05, None),
    ],
)
def test_is_hit(signal: str, ret: float, expected: bool | None) -> None:
    assert is_hit(signal, ret) is expected


def test_horizon_stats_hit_rate_excludes_neutral() -> None:
    outcomes = [
        Outcome("bullish", 0.8, 0.05),  # hit
        Outcome("bullish", 0.5, -0.02),  # miss
        Outcome("bearish", 0.2, -0.04),  # hit
        Outcome("bearish", 0.9, 0.01),  # miss
        Outcome("bullish", 1.0, 0.03),  # hit
        Outcome("neutral", 0.1, 0.10),  # excluded
    ]
    stats = horizon_stats(7, outcomes)

    assert stats.evaluated == 6
    assert stats.directional == 5
    assert stats.hits == 3
    assert stats.hit_rate == 0.6
    assert stats.by_signal["bullish"].count == 3
    assert stats.by_signal["bullish"].avg_return == pytest.approx(0.02)
    assert stats.by_signal["bearish"].avg_return == pytest.approx(-0.015)
    assert stats.by_signal["neutral"].avg_return == pytest.approx(0.10)

    buckets = {b.bucket: b for b in stats.by_confidence}
    assert (buckets["0.0-0.4"].count, buckets["0.0-0.4"].hits) == (1, 1)
    assert (buckets["0.4-0.7"].count, buckets["0.4-0.7"].hit_rate) == (1, 0.0)
    # 0.8 hit, 0.9 miss, 1.0 hit (1.0 belongs to the top bucket)
    assert (buckets["0.7-1.0"].count, buckets["0.7-1.0"].hits) == (3, 2)


def test_horizon_stats_benchmark_and_base_rate() -> None:
    outcomes = [
        Outcome("bullish", 0.5, 0.03, benchmark=0.01),  # up and beat SPY: hit, relative hit
        Outcome("bullish", 0.5, 0.01, benchmark=0.04),  # up but lagged SPY: hit, relative miss
        Outcome("bearish", 0.5, 0.02, benchmark=0.05),  # up (miss) but lagged SPY: relative hit
        Outcome("neutral", 0.1, -0.01, benchmark=0.00),  # excluded from (relative) hit rates
        Outcome("bullish", 0.5, 0.02),  # no benchmark: counted only in absolute stats
    ]
    stats = horizon_stats(7, outcomes)

    assert (stats.directional, stats.hits) == (4, 3)
    assert (stats.relative_directional, stats.relative_hits) == (3, 2)
    assert stats.relative_hit_rate == pytest.approx(0.6667, abs=1e-4)
    assert stats.base_rate_up == 0.8  # 4 of 5 went up
    assert stats.avg_benchmark_return == pytest.approx(0.025)
    assert stats.by_signal["bullish"].avg_excess_return == pytest.approx(-0.005)
    assert stats.by_signal["bearish"].avg_excess_return == pytest.approx(-0.03)


def test_per_type_hit_rates_and_chance_baseline() -> None:
    # 3 of 5 stocks rose, 2 fell.
    outcomes = [
        Outcome("bullish", 0.5, 0.02),  # hit
        Outcome("bullish", 0.5, -0.01),  # miss
        Outcome("bearish", 0.5, -0.03),  # hit
        Outcome("neutral", 0.2, 0.01),
        Outcome("neutral", 0.2, 0.04),
    ]
    stats = horizon_stats(7, outcomes)
    bull, bear = stats.by_signal["bullish"], stats.by_signal["bearish"]
    assert (bull.hits, bull.hit_rate, bull.expected_hit_rate) == (1, 0.5, 0.6)
    assert (bear.hits, bear.hit_rate, bear.expected_hit_rate) == (1, 1.0, 0.4)
    assert stats.by_signal["neutral"].hit_rate is None
    # Random calls with this mix (2 bullish at 60%, 1 bearish at 40%) would hit 53.3%.
    assert stats.expected_hit_rate == pytest.approx(0.5333, abs=1e-4)


def test_wilson_interval() -> None:
    assert wilson_interval(0, 0) is None
    low, high = wilson_interval(29, 45)
    assert low == pytest.approx(0.4986, abs=1e-3)
    assert high == pytest.approx(0.7678, abs=1e-3)
    # Always inside [0, 1], even at the extremes.
    assert wilson_interval(5, 5)[1] == 1.0
    assert wilson_interval(0, 5)[0] == 0.0


@dataclass
class FakeSignal:
    ticker: str
    as_of_date: date
    price_date: date | None


def test_independent_windows_keeps_newest_per_ticker_and_window() -> None:
    saturday = FakeSignal("AAPL", date(2026, 10, 31), date(2026, 10, 30))
    monday = FakeSignal("AAPL", date(2026, 11, 2), date(2026, 10, 30))  # same Friday close
    tuesday = FakeSignal("AAPL", date(2026, 11, 3), date(2026, 11, 2))
    other = FakeSignal("MSFT", date(2026, 11, 2), date(2026, 10, 30))
    legacy = FakeSignal("KO", date(2026, 11, 2), None)  # falls back to as_of_date

    kept = independent_windows([saturday, monday, tuesday, other, legacy])
    assert saturday not in kept
    assert {id(s) for s in kept} == {id(monday), id(tuesday), id(other), id(legacy)}


def test_horizon_stats_empty() -> None:
    stats = horizon_stats(30, [])
    assert stats.hit_rate is None
    assert stats.hit_rate_ci is None and stats.expected_hit_rate is None
    assert stats.by_signal["bullish"].avg_return is None
    assert all(b.hit_rate is None for b in stats.by_confidence)
