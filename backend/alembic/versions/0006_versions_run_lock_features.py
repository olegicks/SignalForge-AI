"""strategy versions, run lock, features, used news

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-17

Backwards compatible: every new column is nullable or has a default, and existing signals are
labelled as the first strategy version (llm_v1 / prompt v1 / features f1).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # --- versions and the new prediction target on signals -------------------------------
    op.add_column(
        "signals", sa.Column("strategy", sa.String(32), server_default="llm_v1", nullable=False)
    )
    op.add_column(
        "signals", sa.Column("prompt_version", sa.String(16), server_default="v1", nullable=False)
    )
    op.add_column(
        "signals", sa.Column("feature_version", sa.String(16), server_default="f1", nullable=False)
    )
    # Market-relative prediction: will the stock beat SPY over the horizon?
    op.add_column("signals", sa.Column("relative_signal", sa.String(16), nullable=True))
    op.add_column("signals", sa.Column("p_outperform_7d", sa.Float(), nullable=True))
    op.add_column("signals", sa.Column("p_outperform_30d", sa.Float(), nullable=True))
    # Walk-forward calibrated versions of the probabilities (null = not enough history yet).
    op.add_column("signals", sa.Column("p_calibrated_7d", sa.Float(), nullable=True))
    op.add_column("signals", sa.Column("p_calibrated_30d", sa.Float(), nullable=True))
    # Quantitative inputs computed in code, and the model's per-news assessment.
    op.add_column("signals", sa.Column("features", JSONB(), nullable=True))
    op.add_column("signals", sa.Column("news_assessment", JSONB(), nullable=True))
    op.create_check_constraint(
        "ck_signal_relative",
        "signals",
        "relative_signal IS NULL OR relative_signal IN ('outperform', 'underperform', 'neutral')",
    )
    op.create_index("ix_signals_strategy", "signals", ["strategy"])

    # --- which news items each signal actually used -----------------------------------------
    op.create_table(
        "signal_news",
        sa.Column("signal_id", sa.Integer(), sa.ForeignKey("signals.id", ondelete="CASCADE")),
        sa.Column(
            "news_item_id", sa.Integer(), sa.ForeignKey("news_items.id", ondelete="CASCADE")
        ),
        # The number the item had in the prompt, which the model cites.
        sa.Column("source_id", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("signal_id", "news_item_id"),
    )

    # --- one run per trading date, whoever orchestrates it ----------------------------------
    op.add_column("pipeline_runs", sa.Column("trading_date", sa.Date(), nullable=True))
    op.add_column(
        "pipeline_runs",
        sa.Column("orchestrator", sa.String(16), server_default="github", nullable=False),
    )
    # Partial unique index: old rows (no trading date) and ad-hoc subset runs are unaffected.
    op.create_index(
        "uq_pipeline_runs_trading_date",
        "pipeline_runs",
        ["trading_date"],
        unique=True,
        postgresql_where=sa.text("trading_date IS NOT NULL"),
    )
    # Per-ticker results of a run, so a retried ticker is counted once.
    op.create_table(
        "run_tickers",
        sa.Column("run_id", sa.Integer(), sa.ForeignKey("pipeline_runs.id", ondelete="CASCADE")),
        sa.Column("ticker", sa.String(16)),
        sa.Column("ok", sa.Boolean(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("output_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("run_id", "ticker"),
    )


def downgrade() -> None:
    op.drop_table("run_tickers")
    op.drop_index("uq_pipeline_runs_trading_date", table_name="pipeline_runs")
    op.drop_column("pipeline_runs", "orchestrator")
    op.drop_column("pipeline_runs", "trading_date")
    op.drop_table("signal_news")
    op.drop_index("ix_signals_strategy", table_name="signals")
    op.drop_constraint("ck_signal_relative", "signals", type_="check")
    for column in (
        "news_assessment",
        "features",
        "p_calibrated_30d",
        "p_calibrated_7d",
        "p_outperform_30d",
        "p_outperform_7d",
        "relative_signal",
        "feature_version",
        "prompt_version",
        "strategy",
    ):
        op.drop_column("signals", column)
