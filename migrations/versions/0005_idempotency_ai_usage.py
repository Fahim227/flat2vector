"""idempotency request hash and daily AI usage

Revision ID: 0005
Revises: 0004
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("request_hash", sa.Text(), nullable=True))
    op.create_table(
        "ai_usage_daily",
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("calls", sa.Integer(), nullable=False),
        sa.Column("estimated_cost_usd", sa.Numeric(10, 4), nullable=False),
        sa.PrimaryKeyConstraint("day", name=op.f("pk_ai_usage_daily")),
    )


def downgrade() -> None:
    op.drop_table("ai_usage_daily")
    op.drop_column("jobs", "request_hash")
