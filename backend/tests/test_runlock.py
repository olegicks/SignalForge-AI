from datetime import date

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core.models import PipelineRun
from pipeline.runlock import RunAlreadyClaimed, claim_run, record_ticker, run_totals

DAY = date(2026, 12, 15)


def test_one_run_per_trading_date(db_session: Session) -> None:
    first = claim_run(db_session, DAY, orchestrator="n8n", model="m")
    with pytest.raises(RunAlreadyClaimed) as exc:
        claim_run(db_session, DAY, orchestrator="github", model="m")
    assert exc.value.run.id == first.id
    assert "n8n" in str(exc.value)
    count = select(func.count()).select_from(PipelineRun).where(PipelineRun.trading_date == DAY)
    assert db_session.scalar(count) == 1


def test_a_failed_run_can_be_claimed_again(db_session: Session) -> None:
    first = claim_run(db_session, DAY, orchestrator="n8n", model="m")
    first.status = "failed"
    db_session.commit()
    again = claim_run(db_session, DAY, orchestrator="github", model="m")
    assert again.id == first.id
    assert (again.status, again.orchestrator) == ("running", "github")


def test_force_reopens_a_finished_run(db_session: Session) -> None:
    first = claim_run(db_session, DAY, orchestrator="github", model="m")
    first.status = "success"
    db_session.commit()
    assert claim_run(db_session, DAY, orchestrator="github", model="m", force=True).id == first.id


def test_other_dates_and_adhoc_runs_are_independent(db_session: Session) -> None:
    claim_run(db_session, DAY, orchestrator="n8n", model="m")
    claim_run(db_session, date(2026, 12, 16), orchestrator="n8n", model="m")
    db_session.add_all([PipelineRun(model="m"), PipelineRun(model="m")])  # no trading date
    db_session.flush()


def test_retried_ticker_is_counted_once(db_session: Session) -> None:
    run = claim_run(db_session, DAY, orchestrator="n8n", model="m")
    record_ticker(db_session, run.id, "AAPL", ok=False, error="timeout")
    record_ticker(db_session, run.id, "AAPL", ok=True, input_tokens=100, output_tokens=20)
    record_ticker(db_session, run.id, "MSFT", ok=False, error="no data")
    db_session.flush()

    totals = run_totals(db_session, run.id)
    assert (totals.processed, totals.failed) == (1, 1)
    assert (totals.input_tokens, totals.output_tokens) == (100, 20)
    assert totals.errors == ["MSFT: no data"]
