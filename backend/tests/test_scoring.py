"""The full scoring path with prompt v2: real news selection, features, analyzer parsing,
validation and storage; only yfinance and the OpenAI client are replaced."""

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pandas as pd
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from core.config import Settings
from core.models import PipelineRun, Signal, SignalNews
from pipeline import scoring
from pipeline.analyzer.base import LLMSignalV2, NewsAssessment
from pipeline.analyzer.openai_analyzer import OpenAIAnalyzer
from pipeline.collectors import news as news_module
from pipeline.collectors.news import NewsArticle
from pipeline.watchlist import WatchlistEntry

AS_OF = date(2026, 12, 16)  # run date; the last completed session is Tue 2026-12-15
CLOSE = datetime(2026, 12, 15, 21, 0, tzinfo=UTC)
ENTRY = WatchlistEntry(
    ticker="NVDA", name="NVIDIA", query="Nvidia stock", aliases=["Nvidia"], sector_etf="SMH"
)


def item(title: str, hours_before_close: float, n: int) -> NewsArticle:
    return NewsArticle(
        title=title,
        summary=None,
        url=f"https://news.example.com/{n}",
        source="Reuters",
        published_at=CLOSE - timedelta(hours=hours_before_close),
    )


SUPPLIED = [
    item("Nvidia raises guidance on data-center demand", 3, 1),
    item("Nvidia stock: analysts lift targets", 5, 2),
    item("5 AI stocks to watch this week", 4, 3),  # not about Nvidia -> filtered out
    item("Nvidia slides after the bell on export news", -2, 4),  # after the close -> look-ahead
]


def closes(start: float, end: float) -> pd.Series:
    index = pd.bdate_range("2026-09-01", "2026-12-15", tz="America/New_York")
    step = (end - start) / (len(index) - 1)
    return pd.Series([start + i * step for i in range(len(index))], index=index)


@pytest.fixture
def fake_market(monkeypatch: pytest.MonkeyPatch) -> None:
    stock = closes(100, 120)
    history = pd.DataFrame({"Close": stock, "Volume": 1000.0})
    # Include a live session on the run date: completed_sessions must drop it.
    live = pd.DataFrame(
        {"Close": [999.0], "Volume": [1.0]},
        index=[pd.Timestamp("2026-12-16 10:00", tz="America/New_York")],
    )
    monkeypatch.setattr(scoring, "fetch_history", lambda _t: pd.concat([history, live]))
    monkeypatch.setattr(
        scoring, "benchmark_closes", lambda symbol, _d: closes(400, 410) if symbol else None
    )
    monkeypatch.setattr(scoring, "earnings_dates", lambda *_: (date(2026, 11, 19),))
    monkeypatch.setattr(news_module, "fetch_yahoo_news", lambda _t: [])
    monkeypatch.setattr(news_module, "fetch_google_news", lambda *_: [])


def v2_reply() -> SimpleNamespace:
    parsed = LLMSignalV2(
        news=[
            NewsAssessment(id=1, event_type="guidance", novelty="new", impact="positive"),
            NewsAssessment(id=2, event_type="noise", novelty="unclear", impact="neutral"),
            NewsAssessment(id=7, event_type="macro", novelty="new", impact="negative"),
        ],
        relative_signal="outperform",
        p_outperform_7d=0.63,
        p_outperform_30d=1.4,  # out of range: clamped
        signal="bullish",
        risk="medium",
        reasoning="Raised guidance is new and material.",
        key_factors=["guidance raised"],
        source_ids=[1, 2, 9],
    )
    return SimpleNamespace(
        output_parsed=parsed,
        usage=SimpleNamespace(input_tokens=900, output_tokens=210),
        status="completed",
        incomplete_details=None,
    )


def test_full_v2_scoring_path(db_session: Session, fake_market: None) -> None:
    client = MagicMock()
    client.responses.parse.return_value = v2_reply()
    settings = Settings(_env_file=None, openai_model="m", analyzer_prompt_version="v2")
    analyzer = OpenAIAnalyzer(settings, client=client)
    run = PipelineRun(model="m")
    db_session.add(run)
    db_session.flush()

    outcome = scoring.score_ticker(
        ENTRY,
        settings=settings,
        session=db_session,
        analyzer=analyzer,
        run_id=run.id,
        as_of_date=AS_OF,
        now=datetime(2026, 12, 16, 13, 0, tzinfo=UTC),
        extra_news=SUPPLIED,
    )
    db_session.flush()

    # The model saw only relevant news published before the close, numbered, without URLs.
    prompt = client.responses.parse.call_args.kwargs["input"]
    assert "raises guidance" in prompt and "analysts lift targets" in prompt
    assert "5 AI stocks" not in prompt and "after the bell" not in prompt
    assert "https://" not in prompt
    assert "Prices as of the 2026-12-15 close" in prompt
    assert "vs SPY" in prompt and "vs SMH 30d" in prompt
    assert client.responses.parse.call_args.kwargs["text_format"] is LLMSignalV2
    assert client.responses.parse.call_args.kwargs["max_output_tokens"] == 900

    signal = db_session.scalars(select(Signal)).one()
    assert (signal.strategy, signal.prompt_version, signal.feature_version) == (
        "llm_v2",
        "v2",
        "f2",
    )
    assert signal.relative_signal == "outperform"
    assert (signal.p_outperform_7d, signal.p_outperform_30d) == (0.63, 1.0)
    assert signal.price_date == date(2026, 12, 15)
    assert float(signal.price_at_signal) == pytest.approx(120.0)  # not the 999 live price
    # Noise (2) and unknown ids (9, 7) never become sources.
    assert signal.sources == ["https://news.example.com/1"]
    assert [a["id"] for a in signal.news_assessment] == [1, 2]
    assert signal.features["rel_spy_30d"] is not None
    assert signal.features["days_since_earnings"] == 26

    links = db_session.scalars(select(SignalNews).order_by(SignalNews.source_id)).all()
    assert [link.source_id for link in links] == [1, 2]
    assert outcome.result.input_tokens == 900


def test_relative_call_that_contradicts_its_probability_becomes_neutral(
    db_session: Session, fake_market: None
) -> None:
    reply = v2_reply()
    reply.output_parsed.p_outperform_7d = 0.42  # "outperform" but below 0.5
    client = MagicMock()
    client.responses.parse.return_value = reply
    settings = Settings(_env_file=None, openai_model="m", analyzer_prompt_version="v2")
    outcome = scoring.score_ticker(
        ENTRY,
        settings=settings,
        session=None,
        analyzer=OpenAIAnalyzer(settings, client=client),
        run_id=None,
        as_of_date=AS_OF,
        now=datetime(2026, 12, 16, 13, 0, tzinfo=UTC),
        extra_news=SUPPLIED,
    )
    assert outcome.result.relative_signal == "neutral"
    assert outcome.result.score == 5  # derived from p = 0.42 -> round(1 + 3.78)
    assert outcome.result.confidence == pytest.approx(0.16)


def test_no_relevant_news_skips_the_model(db_session: Session, fake_market: None) -> None:
    client = MagicMock()
    settings = Settings(_env_file=None, openai_model="m", analyzer_prompt_version="v2")
    outcome = scoring.score_ticker(
        ENTRY,
        settings=settings,
        session=None,
        analyzer=OpenAIAnalyzer(settings, client=client),
        run_id=None,
        as_of_date=AS_OF,
        now=datetime(2026, 12, 16, 13, 0, tzinfo=UTC),
        extra_news=[SUPPLIED[2], SUPPLIED[3]],  # unrelated + after the close
    )
    client.responses.parse.assert_not_called()
    assert (outcome.result.relative_signal, outcome.result.p_outperform_7d) == ("neutral", 0.5)
