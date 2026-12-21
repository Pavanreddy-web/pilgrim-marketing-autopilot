"""Add immutable product context and generation idempotency records.

Revision ID: 0002_generation
Revises: 0001_initial_schema
"""
from typing import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "0002_generation"
down_revision: str | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "content_revisions",
        sa.Column("product_skus", sa.JSON(), nullable=False, server_default="[]"),
    )
    op.create_table(
        "generation_requests",
        sa.Column("idempotency_key", sa.String(255), primary_key=True),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="processing"),
        sa.Column("result_json", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "status IN ('processing', 'succeeded', 'partial', 'failed')",
            name="ck_generation_requests_status",
        ),
    )


def downgrade() -> None:
    op.drop_table("generation_requests")
    op.drop_column("content_revisions", "product_skus")
