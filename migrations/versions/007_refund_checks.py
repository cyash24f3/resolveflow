"""Audit verified Stripe sandbox refund notifications."""

import sqlalchemy as sa
from alembic import op

revision = "007"
down_revision = "006"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "refund_checks",
        sa.Column("event_id", sa.String(), primary_key=True),
        sa.Column("effect_id", sa.String(), sa.ForeignKey("effects.id"), nullable=False),
        sa.Column("refund_id", sa.String(), nullable=False),
        sa.Column("result", sa.String(), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        if_not_exists=True,
    )
    for column in ("effect_id", "refund_id"):
        op.create_index(f"ix_refund_checks_{column}", "refund_checks", [column], if_not_exists=True)


def downgrade():
    op.drop_table("refund_checks")
