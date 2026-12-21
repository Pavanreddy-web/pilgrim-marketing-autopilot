"""Create the initial content operations schema.

Revision ID: 0001_initial_schema
Revises:
"""
from typing import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "0001_initial_schema"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "content_pillars",
        sa.Column("id", sa.String(80), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False, unique=True),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("share_of_posts", sa.Numeric(5, 2), nullable=False),
        sa.CheckConstraint(
            "share_of_posts >= 0 AND share_of_posts <= 100",
            name="ck_content_pillars_share_range",
        ),
    )
    op.create_table(
        "pillar_channels",
        sa.Column(
            "pillar_id",
            sa.String(80),
            sa.ForeignKey("content_pillars.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("channel", sa.String(40), primary_key=True),
    )
    op.create_table(
        "products",
        sa.Column("sku", sa.String(40), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("price_inr", sa.Numeric(10, 2), nullable=False),
        sa.Column("pack_size", sa.String(80), nullable=False),
        sa.Column("key_facts", sa.JSON(), nullable=False),
        sa.Column("sweetened_with", sa.String(100), nullable=False),
    )
    op.create_table(
        "topics",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column(
            "pillar_id",
            sa.String(80),
            sa.ForeignKey("content_pillars.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("source", sa.String(16), nullable=False, server_default="seed"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("source IN ('seed', 'user')", name="ck_topics_source"),
    )
    op.create_index("ix_topics_pillar_id", "topics", ["pillar_id"])
    op.create_table(
        "content_items",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "topic_id",
            sa.String(40),
            sa.ForeignKey("topics.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("channel", sa.String(40), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="draft"),
        sa.Column("current_revision_number", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("approved_revision_number", sa.Integer(), nullable=True),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("provider_post_id", sa.String(255), nullable=True),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "status IN ('draft', 'approved', 'scheduled', 'publishing', "
            "'published', 'failed', 'cancelled')",
            name="ck_content_items_status",
        ),
    )
    op.create_index(
        "ix_content_items_status_scheduled_at",
        "content_items",
        ["status", "scheduled_at"],
    )
    op.create_table(
        "content_revisions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "content_item_id",
            sa.Uuid(),
            sa.ForeignKey("content_items.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("revision_number", sa.Integer(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("subject", sa.String(200), nullable=True),
        sa.Column("source", sa.String(20), nullable=False, server_default="ai"),
        sa.Column("validation_findings", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approved_by", sa.String(255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("content_item_id", "revision_number", name="uq_revision_item_number"),
    )
    op.create_index("ix_content_revisions_content_item_id", "content_revisions", ["content_item_id"])
    op.create_table(
        "publish_attempts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "content_item_id",
            sa.Uuid(),
            sa.ForeignKey("content_items.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("revision_number", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(255), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("provider_status_code", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.String(100), nullable=True),
        sa.Column("provider_post_id", sa.String(255), nullable=True),
        sa.Column("retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("idempotency_key", name="uq_publish_attempt_idempotency_key"),
    )
    op.create_index(
        "ix_publish_attempts_item_created_at",
        "publish_attempts",
        ["content_item_id", "created_at"],
    )
    op.create_table(
        "performance_metrics",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "content_item_id",
            sa.Uuid(),
            sa.ForeignKey("content_items.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source", sa.String(40), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("metrics", sa.JSON(), nullable=False),
        sa.UniqueConstraint("content_item_id", "source", "captured_at", name="uq_metric_capture"),
    )
    op.create_index(
        "ix_performance_metrics_content_item_id",
        "performance_metrics",
        ["content_item_id"],
    )
    op.create_table(
        "channel_accounts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("channel", sa.String(40), nullable=False),
        sa.Column("external_account_id", sa.String(255), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("channel", "external_account_id", name="uq_channel_account_external_id"),
    )


def downgrade() -> None:
    op.drop_table("channel_accounts")
    op.drop_index("ix_performance_metrics_content_item_id", table_name="performance_metrics")
    op.drop_table("performance_metrics")
    op.drop_index("ix_publish_attempts_item_created_at", table_name="publish_attempts")
    op.drop_table("publish_attempts")
    op.drop_index("ix_content_revisions_content_item_id", table_name="content_revisions")
    op.drop_table("content_revisions")
    op.drop_index("ix_content_items_status_scheduled_at", table_name="content_items")
    op.drop_table("content_items")
    op.drop_index("ix_topics_pillar_id", table_name="topics")
    op.drop_table("topics")
    op.drop_table("products")
    op.drop_table("pillar_channels")
    op.drop_table("content_pillars")
