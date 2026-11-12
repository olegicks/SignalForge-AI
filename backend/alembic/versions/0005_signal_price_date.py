"""signal price date

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-12
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # The trading session whose close is price_at_signal. Signals made on a weekend and on the
    # following Monday share that close and their target closes, so they measure the same
    # price move; the track record counts such a window once.
    op.add_column("signals", sa.Column("price_date", sa.Date(), nullable=True))
    op.execute(
        """
        UPDATE signals s SET price_date = (
            SELECT max(b.date) FROM price_bars b
            WHERE b.ticker = s.ticker AND b.date < s.as_of_date
        )
        """
    )


def downgrade() -> None:
    op.drop_column("signals", "price_date")
