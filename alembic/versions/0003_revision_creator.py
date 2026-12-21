"""Record the actor who created each content revision.

Revision ID: 0003_revision_creator
Revises: 0002_generation
"""
from typing import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "0003_revision_creator"
down_revision: str | None = "0002_generation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "content_revisions",
        sa.Column("created_by", sa.String(length=255), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("content_revisions", "created_by")
