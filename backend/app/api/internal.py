"""Internal endpoints for an orchestrator (n8n). Not part of the public, read-only API.

Every route needs `Authorization: Bearer <INTERNAL_API_TOKEN>`. Without a configured token the
whole router answers 503, so it can never be open by accident. The heavy, testable logic stays
in Python (pipeline.scoring, pipeline.evaluate, pipeline.embed); n8n only sequences the calls,
fetches RSS feeds, and handles retries and notifications.
"""

import logging
import secrets
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from functools import lru_cache
from typing import Annotated
from urllib.parse import quote_plus

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from core.config import get_settings
from core.db import get_session
from core.models import PipelineRun
from pipeline.analyzer import Analyzer, AnalyzerError, get_analyzer
from pipeline.collectors.news import GOOGLE_NEWS_URL, NewsArticle
from pipeline.embed import embed_pending
from pipeline.embeddings import EmbeddingError, OpenAIEmbedder
from pipeline.evaluate import evaluate_signals
from pipeline.run import final_status
from pipeline.runlock import RunAlreadyClaimed, claim_run, finish_run, record_ticker, run_totals
from pipeline.scoring import Calibrator, score_ticker
from pipeline.watchlist import WatchlistEntry, load_watchlist

logger = logging.getLogger(__name__)


def require_token(authorization: Annotated[str | None, Header()] = None) -> None:
    expected = get_settings().internal_api_token.get_secret_value()
    if not expected:
        raise HTTPException(status_code=503, detail="Internal API is disabled (no token set).")
    supplied = (authorization or "").removeprefix("Bearer ").strip()
    if not secrets.compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Invalid or missing bearer token.")


router = APIRouter(prefix="/internal", tags=["internal"], dependencies=[Depends(require_token)])
SessionDep = Annotated[Session, Depends(get_session)]


@lru_cache
def _analyzer() -> Analyzer:
    return get_analyzer(get_settings())


def get_internal_analyzer() -> Analyzer:
    try:
        return _analyzer()
    except AnalyzerError as exc:
        raise HTTPException(status_code=503, detail=f"Analyzer not configured: {exc}") from exc


def _run_or_404(session: Session, run_id: int) -> PipelineRun:
    run = session.get(PipelineRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
    return run


def _watchlist() -> list[WatchlistEntry]:
    settings = get_settings()
    return load_watchlist(settings.watchlist_path, settings.max_tickers_per_run)


# --- models ------------------------------------------------------------------------------------


class StartRunIn(BaseModel):
    trading_date: date | None = Field(default=None, description="Defaults to today (UTC)")
    orchestrator: str = "n8n"
    force: bool = False


class RunOut(BaseModel):
    run_id: int
    trading_date: date | None
    status: str
    orchestrator: str


class WatchlistItemOut(BaseModel):
    ticker: str
    name: str
    query: str
    rss_url: str = Field(description="Google News RSS for this ticker (n8n's RSS Read node)")


class NewsIn(BaseModel):
    """An RSS item as n8n's RSS Read node delivers it (extra fields are ignored)."""

    title: str
    link: str
    pubDate: str | None = None  # noqa: N815 - the RSS node's field name
    isoDate: str | None = None  # noqa: N815
    source: str | None = None
    contentSnippet: str | None = None  # noqa: N815


class ScoreIn(BaseModel):
    news: list[NewsIn] = []


class ScoreOut(BaseModel):
    ticker: str
    ok: bool
    error: str | None = None
    signal_id: int | None = None
    signal: str | None = None
    relative_signal: str | None = None
    p_outperform_7d: float | None = None
    p_calibrated_7d: float | None = None
    news_used: int = 0
    input_tokens: int = 0
    output_tokens: int = 0


class FinishIn(BaseModel):
    embedding_tokens: int = 0
    errors: list[str] = []


class FinishOut(RunOut):
    tickers_processed: int
    tickers_failed: int
    input_tokens: int
    output_tokens: int
    embedding_tokens: int
    est_cost_usd: float


class FailIn(BaseModel):
    error: str = Field(max_length=4000)


def _run_out(run: PipelineRun) -> RunOut:
    return RunOut(
        run_id=run.id,
        trading_date=run.trading_date,
        status=run.status,
        orchestrator=run.orchestrator,
    )


def _parse_rss(item: NewsIn) -> NewsArticle | None:
    raw = item.isoDate or item.pubDate
    if not raw:
        return None
    try:
        published = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        try:
            published = parsedate_to_datetime(raw)
        except (TypeError, ValueError):
            return None
    source = item.source or "Google News"
    title = item.title.strip().removesuffix(f" - {source}").strip()
    return NewsArticle(
        title=title,
        summary=None,
        url=item.link,
        source=source,
        published_at=published.astimezone(UTC),
    )


# --- routes ------------------------------------------------------------------------------------


@router.post("/runs", response_model=RunOut)
def start_run(
    body: StartRunIn,
    session: SessionDep,
    analyzer: Annotated[Analyzer, Depends(get_internal_analyzer)],
) -> RunOut:
    """Claim the run for a trading date. 409 if another run (e.g. GitHub's) already has it."""
    trading_date = body.trading_date or datetime.now(UTC).date()
    try:
        run = claim_run(
            session,
            trading_date,
            orchestrator=body.orchestrator,
            model=analyzer.model_name,
            force=body.force,
        )
    except RunAlreadyClaimed as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _run_out(run)


@router.get("/watchlist", response_model=list[WatchlistItemOut])
def watchlist() -> list[WatchlistItemOut]:
    settings = get_settings()
    days = max(1, -(-settings.news_lookback_hours // 24) + 1)
    return [
        WatchlistItemOut(
            ticker=e.ticker,
            name=e.name,
            query=e.query,
            rss_url=GOOGLE_NEWS_URL.format(query=quote_plus(e.query), days=days),
        )
        for e in _watchlist()
    ]


@router.post("/runs/{run_id}/tickers/{ticker}/score", response_model=ScoreOut)
def score(
    run_id: int,
    ticker: str,
    body: ScoreIn,
    session: SessionDep,
    analyzer: Annotated[Analyzer, Depends(get_internal_analyzer)],
) -> ScoreOut:
    """Score one ticker (prices, features, news hygiene, model, storage) for a running run.

    News n8n fetched is merged with what the backend fetches itself. A failure is recorded
    against the run and returned as ok=false, so the workflow can carry on with the next ticker.
    """
    run = _run_or_404(session, run_id)
    if run.status != "running":
        raise HTTPException(status_code=409, detail=f"Run {run_id} is {run.status}, not running")
    entries = {e.ticker: e for e in _watchlist()}
    entry = entries.get(ticker.upper())
    if entry is None:
        raise HTTPException(status_code=404, detail=f"{ticker} is not on the watchlist")

    settings = get_settings()
    as_of = run.trading_date or datetime.now(UTC).date()
    extra = [a for item in body.news if (a := _parse_rss(item)) is not None]
    try:
        calibrator = Calibrator.fit(
            session, analyzer.prompt_version, as_of, settings.calibration_min_samples
        )
        outcome = score_ticker(
            entry,
            settings=settings,
            session=session,
            analyzer=analyzer,
            run_id=run.id,
            as_of_date=as_of,
            now=datetime.now(UTC),
            extra_news=extra,
            calibrator=calibrator,
        )
    except Exception as exc:
        session.rollback()
        error = f"{type(exc).__name__}: {exc}"
        logger.error("internal score failed ticker=%s error=%s", entry.ticker, error)
        record_ticker(session, run.id, entry.ticker, ok=False, error=error)
        session.commit()
        return ScoreOut(ticker=entry.ticker, ok=False, error=error)

    result = outcome.result
    record_ticker(
        session,
        run.id,
        entry.ticker,
        ok=True,
        input_tokens=result.input_tokens if result else 0,
        output_tokens=result.output_tokens if result else 0,
    )
    session.commit()
    return ScoreOut(
        ticker=entry.ticker,
        ok=True,
        signal_id=outcome.signal_id,
        signal=result.signal if result else None,
        relative_signal=result.relative_signal if result else None,
        p_outperform_7d=result.p_outperform_7d if result else None,
        p_calibrated_7d=calibrator.apply(7, result.p_outperform_7d) if result else None,
        news_used=outcome.news_count,
        input_tokens=result.input_tokens if result else 0,
        output_tokens=result.output_tokens if result else 0,
    )


@router.post("/evaluate")
def evaluate(session: SessionDep) -> dict:
    """Fill in 7d/30d outcomes for matured signals."""
    summary = evaluate_signals(session, today=datetime.now(UTC).date())
    session.commit()
    return summary.__dict__


@router.post("/embed")
def embed(session: SessionDep) -> dict:
    """Embed news and signals that have no vector yet (for Ask the news)."""
    settings = get_settings()
    try:
        summary = embed_pending(session, OpenAIEmbedder(settings), settings.embedding_batch_size)
    except EmbeddingError as exc:
        raise HTTPException(status_code=503, detail=f"Embedding not configured: {exc}") from exc
    return summary.__dict__


@router.post("/runs/{run_id}/finish", response_model=FinishOut)
def finish(run_id: int, body: FinishIn, session: SessionDep) -> FinishOut:
    """Close the run: status from the per-ticker results, token totals and estimated cost."""
    settings = get_settings()
    run = _run_or_404(session, run_id)
    totals = run_totals(session, run_id)
    cost = settings.estimate_cost_usd(
        totals.input_tokens, totals.output_tokens
    ) + settings.estimate_embedding_cost_usd(body.embedding_tokens)
    finish_run(
        session,
        run,
        status=final_status(totals.processed, totals.failed),
        est_cost_usd=cost,
        embedding_tokens=body.embedding_tokens,
        errors=totals.errors + body.errors,
        totals=totals,
    )
    return FinishOut(
        **_run_out(run).model_dump(),
        tickers_processed=run.tickers_processed,
        tickers_failed=run.tickers_failed,
        input_tokens=run.input_tokens,
        output_tokens=run.output_tokens,
        embedding_tokens=run.embedding_tokens,
        est_cost_usd=float(run.est_cost_usd),
    )


@router.post("/runs/{run_id}/fail", response_model=RunOut)
def fail(run_id: int, body: FailIn, session: SessionDep) -> RunOut:
    """Mark a run failed (n8n's error workflow). Its trading date can then be claimed again."""
    run = _run_or_404(session, run_id)
    finish_run(
        session,
        run,
        status="failed",
        est_cost_usd=float(run.est_cost_usd or 0),
        embedding_tokens=run.embedding_tokens,
        errors=[body.error],
        totals=run_totals(session, run_id),
    )
    return _run_out(run)


@router.post("/runs/fail-latest", response_model=RunOut)
def fail_latest(body: FailIn, session: SessionDep) -> RunOut:
    """Mark the newest still-running n8n run failed (when the error workflow has no run id)."""
    run = session.scalars(
        select(PipelineRun)
        .where(PipelineRun.status == "running", PipelineRun.orchestrator == "n8n")
        .order_by(PipelineRun.started_at.desc())
    ).first()
    if run is None:
        raise HTTPException(status_code=404, detail="No running n8n run")
    return fail(run.id, body, session)
