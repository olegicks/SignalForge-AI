"""The offline evaluation's own logic: no look-ahead in its inputs, honest uncertainty."""

from datetime import UTC, date, datetime, timedelta

import pandas as pd
import pytest

from core.config import Settings
from evaluation.metrics import (
    Prediction,
    chance_rate,
    cluster_bootstrap,
    hit_rate,
    paired_difference,
    summarise,
)
from evaluation.replay import (
    Window,
    _solve,
    logistic_fit,
    news_for,
    realised_excess,
)
from pipeline.collectors.news import NewsArticle
from pipeline.watchlist import WatchlistEntry

ENTRY = WatchlistEntry(ticker="AAPL", name="Apple", query="Apple stock")
WINDOW = Window(
    signal_id=1,
    ticker="AAPL",
    as_of=date(2026, 12, 16),
    price_date=date(2026, 12, 15),
    created_at=datetime(2026, 12, 16, 13, 0, tzinfo=UTC),
    v1_signal="bullish",
    v1_confidence=0.6,
)
CLOSE = datetime(2026, 12, 15, 21, 0, tzinfo=UTC)


def news(title: str, published: datetime) -> NewsArticle:
    return NewsArticle(
        title=title, summary=None, url=f"https://x/{title}", source="R", published_at=published
    )


def test_replay_news_respects_publication_and_storage_times() -> None:
    rows = [
        (news("Apple before close", CLOSE - timedelta(hours=2)), CLOSE),
        # Published after the close: the outcome window already includes its effect.
        (news("Apple after close", CLOSE + timedelta(hours=3)), CLOSE + timedelta(hours=4)),
        # Published in time, but only stored by a later run: the pipeline couldn't have used it.
        (
            news("Apple stored later", CLOSE - timedelta(hours=1)),
            WINDOW.created_at + timedelta(days=1),
        ),
        (news("Markets wrap", CLOSE - timedelta(hours=1)), CLOSE),  # not about Apple
    ]
    selected = news_for(WINDOW, rows, ENTRY, Settings(_env_file=None))
    assert [a.title for a in selected] == ["Apple before close"]


def frame(points: dict[str, float]) -> pd.DataFrame:
    index = pd.DatetimeIndex([pd.Timestamp(d) for d in points])
    return pd.DataFrame({"Close": list(points.values()), "Volume": 1.0}, index=index)


def test_realised_excess_uses_the_price_close_and_first_close_after_target() -> None:
    market = {
        "AAPL": frame({"2026-12-15": 100, "2026-12-22": 105, "2026-12-23": 999}),
        "SPY": frame({"2026-12-15": 400, "2026-12-22": 404, "2026-12-23": 1}),
    }
    # Target Dec 23 for 7 days: first close on/after it is Dec 23 -> excluded because "today"
    # is Dec 23 (not a completed close yet).
    assert realised_excess(market, WINDOW, 7, today=date(2026, 12, 23)) is None
    market["AAPL"].loc[pd.Timestamp("2026-12-23"), "Close"] = 110
    market["SPY"].loc[pd.Timestamp("2026-12-23"), "Close"] = 404
    assert realised_excess(market, WINDOW, 7, today=date(2026, 12, 24)) == pytest.approx(0.09)


def p(day: int, call: str, excess: float, prob: float | None = None) -> Prediction:
    return Prediction(date(2026, 11, day), call, prob, excess)


def test_hit_rate_chance_and_summary() -> None:
    preds = [
        p(2, "outperform", 0.02, 0.7),
        p(2, "underperform", 0.01, 0.4),
        p(3, "outperform", 0.03, 0.6),
        p(3, "neutral", -0.01, 0.5),
    ]
    assert hit_rate(preds) == pytest.approx(2 / 3)
    # 3 of 4 windows beat SPY, 1 lagged: 2 outperform calls at 75%, 1 underperform at 25%.
    assert chance_rate(preds) == pytest.approx((0.75 * 2 + 0.25) / 3)
    s = summarise(preds)
    assert (s["windows"], s["days"], s["calls"], s["coverage"]) == (4, 2, 3, 0.75)
    # Outcomes (beat SPY): yes, yes, yes, no.
    assert s["brier"] == pytest.approx((0.09 + 0.36 + 0.16 + 0.25) / 4, abs=1e-4)


def test_day_clustered_bootstrap_is_wider_than_pretending_independence() -> None:
    # Two days; on each, all calls share the market's fate (all hit or all miss).
    preds = [p(2, "outperform", 0.01)] * 20 + [p(3, "outperform", -0.01)] * 20
    ci = cluster_bootstrap(preds, hit_rate, n=500)
    assert ci[0] == 0.0 and ci[1] == 1.0  # with two effective observations, we know little


def test_paired_difference_flags_only_clear_differences() -> None:
    days = range(1, 29)
    good = [p(d, "outperform", 0.01 if d % 4 else -0.01) for d in days]  # 75% hits
    same = [p(d, "outperform", 0.01 if d % 4 else -0.01) for d in days]
    bad = [p(d, "underperform", 0.01 if d % 4 else -0.01) for d in days]  # 25% hits
    assert paired_difference(good, same)["difference"] == 0.0
    assert paired_difference(good, same)["significant"] is False
    result = paired_difference(good, bad, n=500)
    assert result["difference"] == pytest.approx(0.5)
    assert result["significant"] is True


def test_logistic_fit_recovers_the_direction_of_an_effect() -> None:
    rows = [([x / 10], x > 0) for x in range(-20, 21) if x != 0] * 3
    weights = logistic_fit(rows)
    assert weights[1] > 1  # positive x -> outcome True
    assert _solve([[2.0, 0.0], [0.0, 4.0]], [2.0, 8.0]) == [1.0, 2.0]
