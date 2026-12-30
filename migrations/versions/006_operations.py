"""Monitor worker processes and protect the committed effect ledger."""

import sqlalchemy as sa
from alembic import op

revision = "006"
down_revision = "005"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "worker_heartbeats",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("capacity", sa.Integer(), nullable=False),
        sa.Column("busy", sa.Integer(), nullable=False),
        if_not_exists=True,
    )
    op.execute("""
        CREATE FUNCTION protect_effects() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'Committed effects are append-only';
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER immutable_effects BEFORE UPDATE OR DELETE OR TRUNCATE ON effects
        FOR EACH STATEMENT EXECUTE FUNCTION protect_effects()
    """)


def downgrade():
    op.execute("DROP TRIGGER immutable_effects ON effects")
    op.execute("DROP FUNCTION protect_effects()")
    op.drop_table("worker_heartbeats")
