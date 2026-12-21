"""Tie every publish attempt to its immutable content revision.

Revision ID: 0004_publish_revision_link
Revises: 0003_revision_creator
"""
from typing import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "0004_publish_revision_link"
down_revision: str | None = "0003_revision_creator"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "publish_attempts",
        sa.Column("content_revision_id", sa.Uuid(as_uuid=True), nullable=True),
    )
    op.execute(
        sa.text(
            "UPDATE publish_attempts SET content_revision_id = ("
            "SELECT content_revisions.id FROM content_revisions "
            "WHERE content_revisions.content_item_id = publish_attempts.content_item_id "
            "AND content_revisions.revision_number = publish_attempts.revision_number)"
        )
    )
    with op.batch_alter_table("publish_attempts") as batch_op:
        batch_op.alter_column(
            "content_revision_id",
            existing_type=sa.Uuid(as_uuid=True),
            nullable=False,
        )
        batch_op.create_foreign_key(
            "fk_publish_attempts_content_revision_id",
            "content_revisions",
            ["content_revision_id"],
            ["id"],
            ondelete="RESTRICT",
        )


def downgrade() -> None:
    with op.batch_alter_table("publish_attempts") as batch_op:
        batch_op.drop_constraint(
            "fk_publish_attempts_content_revision_id", type_="foreignkey"
        )
        batch_op.drop_column("content_revision_id")
