"""Carry W3C trace context across deliveries and index the two hot paths."""

import sqlalchemy as sa
from alembic import op

revision = "004"
down_revision = "003"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "jobs", sa.Column("traceparent", sa.String(64), nullable=True), if_not_exists=True
    )
    op.create_index(
        "ix_jobs_ready",
        "jobs",
        ["available_at"],
        if_not_exists=True,
        postgresql_where=sa.text("status IN ('queued','running')"),
    )
    op.create_index("ix_runs_recent", "runs", ["workspace", "created_at"], if_not_exists=True)


def downgrade():
    op.drop_index("ix_runs_recent", table_name="runs")
    op.drop_index("ix_jobs_ready", table_name="jobs")
    op.drop_column("jobs", "traceparent")
