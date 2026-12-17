"""Scoring one ticker: the testable core shared by the CLI pipeline and the /internal API.

Steps: completed price sessions -> features -> news published before that close, relevant to
the company, de-duplicated -> analyzer -> walk-forward calibration -> stored signal, plus the
exact news items the model was given.
"""

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from core.config import Settings
from core.models import NewsItem, Signal, SignalNews
from pipeline.analyzer import AnalysisContext, Analyzer, SignalResult
from pipeline.calibration import PlattModel, fit_or_none
from pipeline.collectors.market import BENCHMARK, benchmark_closes, earnings_dates
from pipeline.collectors.news import NewsArticle, collect_news, price_as_of
from pipeline.collectors.prices import (
    completed_sessions,
    compute_metrics,
    fetch_history,
    recent_closes,
)
from pipeline.features import FEATURE_VERSION, Features, compute_features
from pipeline.storage import store_news, upsert_price_bars, upsert_signal
from pipeline.watchlist import WatchlistEntry

logger = logging.getLogger(__name__)

NO_NEWS_MODEL = "rule:no-news"


@dataclass
class TickerOutcome:
    ticker: str
    last_close: float
    news_count: int
    new_news: int
    result: SignalResult | None = None
    features: Features | None = None
    signal_id: int | None = None
    news: list[NewsArticle] = field(default_factory=list)


def strategy_name(prompt_version: str) -> str:
    return f"llm_{prompt_version}"


def no_news_result(prompt_version: str = "v1") -> SignalResult:
    """Skip the LLM entirely when there is nothing to read: cheaper and more honest."""
    return SignalResult(
        signal="neutral",
        score=5,
        risk="medium",
        confidence=0.0,
        reasoning="No relevant news before the price close, so no view is taken.",
        key_factors=[],
        sources=[],
        model=NO_NEWS_MODEL,
        prompt_version=prompt_version,
        relative_signal="neutral" if prompt_version == "v2" else None,
        p_outperform_7d=0.5 if prompt_version == "v2" else None,
        p_outperform_30d=0.5 if prompt_version == "v2" else None,
    )


@dataclass
class Calibrator:
    """Platt models per horizon, fitted on outcomes matured before the signal date."""

    models: dict[int, PlattModel | None]

    def apply(self, horizon: int, p: float | None) -> float | None:
        model = self.models.get(horizon)
        return model.apply(p) if model is not None and p is not None else None

    @classmethod
    def fit(
        cls, session: Session, prompt_version: str, as_of: date, min_samples: int
    ) -> "Calibrator":
        models: dict[int, PlattModel | None] = {}
        for horizon in (7, 30):
            p_col = getattr(Signal, f"p_outperform_{horizon}d")
            ret_col = getattr(Signal, f"return_{horizon}d")
            bench_col = getattr(Signal, f"benchmark_return_{horizon}d")
            rows = session.execute(
                select(p_col, ret_col, bench_col).where(
                    Signal.prompt_version == prompt_version,
                    p_col.is_not(None),
                    ret_col.is_not(None),
                    bench_col.is_not(None),
                    # Only outcomes that had matured before this signal date.
                    Signal.as_of_date < as_of - timedelta(days=horizon),
                )
            ).all()
            models[horizon] = fit_or_none(
                [p for p, _, _ in rows], [r - b > 0 for _, r, b in rows], min_samples
            )
        return cls(models=models)


def _news_ids(session: Session, articles: list[NewsArticle]) -> list[int]:
    urls = [a.url for a in articles]
    by_url = dict(
        session.execute(select(NewsItem.url, NewsItem.id).where(NewsItem.url.in_(urls))).all()
    )
    return [by_url[u] for u in urls if u in by_url]


def link_news(session: Session, signal_id: int, news_ids: list[int]) -> None:
    """Record which stored items the signal saw, numbered as in the prompt."""
    session.query(SignalNews).filter(SignalNews.signal_id == signal_id).delete()
    if news_ids:
        rows = [
            {"signal_id": signal_id, "news_item_id": nid, "source_id": i}
            for i, nid in enumerate(news_ids, start=1)
        ]
        session.execute(insert(SignalNews).values(rows).on_conflict_do_nothing())


def score_ticker(
    entry: WatchlistEntry,
    *,
    settings: Settings,
    session: Session | None,
    analyzer: Analyzer | None,
    run_id: int | None,
    as_of_date: date,
    now: datetime,
    extra_news: list[NewsArticle] | None = None,
    calibrator: Calibrator | None = None,
) -> TickerOutcome:
    history = completed_sessions(fetch_history(entry.ticker), as_of_date)
    metrics = compute_metrics(entry.ticker, history)
    features = compute_features(
        history,
        spy_closes=benchmark_closes(BENCHMARK, as_of_date),
        sector_closes=benchmark_closes(entry.sector_etf, as_of_date),
        sector_etf=entry.sector_etf,
        earnings_dates=list(earnings_dates(entry.ticker, as_of_date)),
    )
    # Only news published before the close the outcome is measured from: anything later is
    # already part of the measured move.
    articles = collect_news(
        entry.ticker,
        entry.query,
        lookback_hours=settings.news_lookback_hours,
        max_items=settings.max_news_per_ticker,
        now=now,
        cutoff=price_as_of(metrics.last_date),
        names=entry.names,
        extra=extra_news,
    )

    new_news = 0
    if session is not None:
        new_news = store_news(session, entry.ticker, articles)
        upsert_price_bars(session, entry.ticker, recent_closes(history))

    outcome = TickerOutcome(
        ticker=entry.ticker,
        last_close=metrics.last_close,
        news_count=len(articles),
        new_news=new_news,
        features=features,
        news=articles,
    )
    if analyzer is None:
        return outcome

    prompt_version = analyzer.prompt_version
    context = AnalysisContext(
        name=entry.name,
        features=features,
        price_close_label=f"{metrics.last_date.isoformat()} close",
    )
    outcome.result = (
        analyzer.analyze(entry.ticker, metrics, articles, context)
        if articles
        else no_news_result(prompt_version)
    )
    if session is not None and run_id is not None:
        result = outcome.result
        outcome.signal_id = upsert_signal(
            session,
            run_id=run_id,
            ticker=entry.ticker,
            as_of_date=as_of_date,
            result=result,
            price_at_signal=metrics.last_close,
            price_date=metrics.last_date,
            extra={
                "strategy": strategy_name(result.prompt_version),
                "prompt_version": result.prompt_version,
                "feature_version": FEATURE_VERSION,
                "relative_signal": result.relative_signal,
                "p_outperform_7d": result.p_outperform_7d,
                "p_outperform_30d": result.p_outperform_30d,
                "p_calibrated_7d": calibrator.apply(7, result.p_outperform_7d)
                if calibrator
                else None,
                "p_calibrated_30d": calibrator.apply(30, result.p_outperform_30d)
                if calibrator
                else None,
                "features": features.as_dict(),
                "news_assessment": result.news_assessment,
            },
        )
        link_news(session, outcome.signal_id, _news_ids(session, articles))
    return outcome
