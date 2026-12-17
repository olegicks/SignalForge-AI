"""The /internal API an orchestrator (n8n) calls; OpenAI and yfinance are faked."""

from collections.abc import Iterator
from datetime import date

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api import internal
from app.main import app
from core.config import Settings
from core.db import get_session
from core.models import PipelineRun, RunTicker, Signal
from pipeline import scoring
from pipeline.collectors import news as news_module
from tests.test_pipeline import FakeAnalyzer

TOKEN = "test-internal-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
DAY = "2026-12-16"


@pytest.fixture
def client(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("INTERNAL_API_TOKEN", TOKEN)

    def override_session() -> Iterator[Session]:
        yield db_session

    index = pd.bdate_range("2026-09-01", "2026-12-15", tz="America/New_York")
    history = pd.DataFrame({"Close": 100.0, "Volume": 1000.0}, index=index)
    monkeypatch.setattr(
        scoring, "fetch_history", lambda ticker: history if ticker != "MSFT" else 1 / 0
    )
    monkeypatch.setattr(scoring, "benchmark_closes", lambda *_: None)
    monkeypatch.setattr(scoring, "earnings_dates", lambda *_: ())
    monkeypatch.setattr(news_module, "fetch_yahoo_news", lambda _t: [])
    monkeypatch.setattr(news_module, "fetch_google_news", lambda *_: [])

    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[internal.get_internal_analyzer] = lambda: FakeAnalyzer()
    yield TestClient(app)
    app.dependency_overrides.clear()


RSS_ITEM = {
    "title": "Apple raises dividend - Reuters",
    "link": "https://news.example.com/apple-dividend",
    "isoDate": "2026-12-15T15:00:00.000Z",
    "source": "Reuters",
}


def test_requires_a_configured_token(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    assert client.get("/internal/watchlist").status_code == 401
    assert (
        client.get("/internal/watchlist", headers={"Authorization": "Bearer nope"}).status_code
        == 401
    )
    assert client.get("/internal/watchlist", headers=AUTH).status_code == 200
    # With no token configured the endpoints are off entirely.
    monkeypatch.delenv("INTERNAL_API_TOKEN")
    monkeypatch.setattr(internal, "get_settings", lambda: Settings(_env_file=None))
    assert client.get("/internal/watchlist", headers=AUTH).status_code == 503


def test_watchlist_includes_rss_urls(client: TestClient) -> None:
    items = client.get("/internal/watchlist", headers=AUTH).json()
    aapl = next(i for i in items if i["ticker"] == "AAPL")
    assert aapl["rss_url"].startswith("https://news.google.com/rss/search?q=Apple+stock")
    assert "cache-control" not in client.get("/internal/watchlist", headers=AUTH).headers


def test_one_run_per_trading_date(client: TestClient) -> None:
    first = client.post("/internal/runs", json={"trading_date": DAY}, headers=AUTH)
    assert first.status_code == 200 and first.json()["orchestrator"] == "n8n"
    second = client.post("/internal/runs", json={"trading_date": DAY}, headers=AUTH)
    assert second.status_code == 409
    assert "already has run" in second.json()["detail"]


def test_full_orchestrated_run(client: TestClient, db_session: Session) -> None:
    run_id = client.post("/internal/runs", json={"trading_date": DAY}, headers=AUTH).json()[
        "run_id"
    ]

    ok = client.post(
        f"/internal/runs/{run_id}/tickers/aapl/score", json={"news": [RSS_ITEM]}, headers=AUTH
    ).json()
    assert ok["ok"] is True and ok["ticker"] == "AAPL"
    assert ok["news_used"] == 1  # the RSS item n8n supplied, published before the close
    assert ok["signal_id"] is not None

    # A retry of the same ticker replaces its result instead of counting twice.
    client.post(
        f"/internal/runs/{run_id}/tickers/AAPL/score", json={"news": [RSS_ITEM]}, headers=AUTH
    )
    failed = client.post(
        f"/internal/runs/{run_id}/tickers/MSFT/score", json={}, headers=AUTH
    ).json()
    assert failed["ok"] is False and "ZeroDivisionError" in failed["error"]
    assert (
        client.post(
            f"/internal/runs/{run_id}/tickers/ZZZZ/score", json={}, headers=AUTH
        ).status_code
        == 404
    )

    done = client.post(
        f"/internal/runs/{run_id}/finish", json={"embedding_tokens": 40}, headers=AUTH
    ).json()
    assert (done["status"], done["tickers_processed"], done["tickers_failed"]) == ("partial", 1, 1)
    assert done["input_tokens"] == 500 and done["embedding_tokens"] == 40

    assert db_session.scalars(select(Signal)).one().ticker == "AAPL"
    assert len(db_session.scalars(select(RunTicker)).all()) == 2
    # A finished run takes no more scores.
    assert (
        client.post(
            f"/internal/runs/{run_id}/tickers/AAPL/score", json={}, headers=AUTH
        ).status_code
        == 409
    )


def test_fail_marks_the_run_and_frees_the_date(client: TestClient, db_session: Session) -> None:
    run_id = client.post("/internal/runs", json={"trading_date": DAY}, headers=AUTH).json()[
        "run_id"
    ]
    failed = client.post(
        f"/internal/runs/{run_id}/fail", json={"error": "n8n: node X crashed"}, headers=AUTH
    )
    assert failed.json()["status"] == "failed"
    run = db_session.get(PipelineRun, run_id)
    assert "node X crashed" in run.error_summary
    # A failed date can be claimed again (e.g. by a manual retry).
    again = client.post("/internal/runs", json={"trading_date": DAY}, headers=AUTH).json()
    assert again["run_id"] == run_id and again["status"] == "running"


def test_fail_latest_without_a_run_id(client: TestClient) -> None:
    assert (
        client.post("/internal/runs/fail-latest", json={"error": "x"}, headers=AUTH).status_code
        == 404
    )
    client.post("/internal/runs", json={"trading_date": DAY}, headers=AUTH)
    assert (
        client.post("/internal/runs/fail-latest", json={"error": "x"}, headers=AUTH).json()[
            "status"
        ]
        == "failed"
    )


def test_rss_dates_in_both_formats() -> None:
    iso = internal._parse_rss(internal.NewsIn(**RSS_ITEM))
    rfc = internal._parse_rss(
        internal.NewsIn(
            title="T - Reuters",
            link="https://x",
            pubDate="Tue, 15 Dec 2026 15:00:00 GMT",
            source="Reuters",
        )
    )
    assert iso.published_at == rfc.published_at
    assert iso.title == "Apple raises dividend"  # the " - Source" suffix is stripped
    assert internal._parse_rss(internal.NewsIn(title="t", link="l")) is None
    assert date(2026, 12, 15) == iso.published_at.date()
