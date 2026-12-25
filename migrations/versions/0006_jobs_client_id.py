"""anonymous client id ownership of jobs (job list)

Revision ID: 0006
Revises: 0005
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("client_id_hash", sa.Text(), nullable=True))
    op.create_index(
        "ix_jobs_client_id_hash_created_at",
        "jobs",
        ["client_id_hash", "created_at", "id"],
        unique=False,
        postgresql_where=sa.text("client_id_hash IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_jobs_client_id_hash_created_at", table_name="jobs")
    op.drop_column("jobs", "client_id_hash")
