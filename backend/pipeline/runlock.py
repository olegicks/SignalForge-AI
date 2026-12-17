"""One pipeline run per trading date, whichever orchestrator starts it.

The run row's `trading_date` has a partial unique index (migration 0006), and claiming takes a
transaction-scoped advisory lock first, so GitHub Actions and n8n starting at the same moment
still end up with exactly one run. A date whose run failed can be claimed again; a running or
finished one only with `force` (a deliberate re-run).
"""

import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from core.models import PipelineRun, RunTicker

logger = logging.getLogger(__name__)

# Any constant shared by every process that claims runs.
ADVISORY_LOCK_KEY = 0x5F0E_2026


class RunAlreadyClaimed(RuntimeError):
    def __init__(self, run: PipelineRun) -> None:
        super().__init__(
            f"trading date {run.trading_date} already has run {run.id} "
            f"({run.status}, by {run.orchestrator})"
        )
        self.run = run


@dataclass
class RunTotals:
    processed: int
    failed: int
    input_tokens: int
    output_tokens: int
    errors: list[str]


def claim_run(
    session: Session,
    trading_date: date,
    *,
    orchestrator: str,
    model: str | None,
    force: bool = False,
) -> PipelineRun:
    """Create (or re-open) the run for `trading_date`, or raise RunAlreadyClaimed."""
    session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": ADVISORY_LOCK_KEY})
    existing = session.scalar(select(PipelineRun).where(PipelineRun.trading_date == trading_date))
    if existing is not None:
        if existing.status != "failed" and not force:
            session.rollback()
            raise RunAlreadyClaimed(existing)
        logger.info("re-opening run %s for %s (was %s)", existing.id, trading_date, existing.status)
        existing.status = "running"
        existing.orchestrator = orchestrator
        existing.model = model
        existing.started_at = datetime.now(UTC)
        existing.finished_at = None
        existing.error_summary = None
        session.commit()
        return existing
    run = PipelineRun(
        status="running", trading_date=trading_date, orchestrator=orchestrator, model=model
    )
    session.add(run)
    session.commit()
    return run


def record_ticker(
    session: Session,
    run_id: int,
    ticker: str,
    *,
    ok: bool,
    error: str | None = None,
    input_tokens: int = 0,
    output_tokens: int = 0,
) -> None:
    """Upsert one ticker's result; a retry replaces the earlier attempt."""
    row = session.get(RunTicker, (run_id, ticker))
    if row is None:
        row = RunTicker(run_id=run_id, ticker=ticker)
        session.add(row)
    row.ok, row.error = ok, error
    row.input_tokens, row.output_tokens = input_tokens, output_tokens
    row.updated_at = datetime.now(UTC)


def run_totals(session: Session, run_id: int) -> RunTotals:
    rows = session.scalars(select(RunTicker).where(RunTicker.run_id == run_id)).all()
    return RunTotals(
        processed=sum(1 for r in rows if r.ok),
        failed=sum(1 for r in rows if not r.ok),
        input_tokens=sum(r.input_tokens for r in rows),
        output_tokens=sum(r.output_tokens for r in rows),
        errors=[f"{r.ticker}: {r.error}" for r in rows if not r.ok and r.error],
    )


def finish_run(
    session: Session,
    run: PipelineRun,
    *,
    status: str,
    est_cost_usd: float,
    embedding_tokens: int = 0,
    errors: list[str] | None = None,
    totals: RunTotals | None = None,
) -> PipelineRun:
    if totals is not None:
        run.tickers_processed, run.tickers_failed = totals.processed, totals.failed
        run.input_tokens, run.output_tokens = totals.input_tokens, totals.output_tokens
    run.status = status
    run.finished_at = datetime.now(UTC)
    run.embedding_tokens = embedding_tokens
    run.est_cost_usd = Decimal(str(round(est_cost_usd, 6)))
    run.error_summary = "\n".join(errors or [])[:4000] or None
    session.commit()
    return run


def runs_on(session: Session, trading_date: date) -> int:
    stmt = (
        select(func.count())
        .select_from(PipelineRun)
        .where(PipelineRun.trading_date == trading_date)
    )
    return session.scalar(stmt) or 0
