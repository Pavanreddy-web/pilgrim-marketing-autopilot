from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.db.models import ContentItem, ContentRevision, Product
from app.providers.llm import DraftOutput
from app.services.validation import products_mentioned, validate_draft

EDITABLE_STATUSES = ("draft", "approved", "scheduled", "failed")


class ContentNotFound(Exception):
    pass


class RevisionConflict(Exception):
    pass


class ContentNotEditable(Exception):
    pass


class ApprovalBlocked(Exception):
    pass


def _load_item(session: Session, content_id: UUID) -> ContentItem:
    item = session.scalar(
        select(ContentItem)
        .options(selectinload(ContentItem.revisions))
        .where(ContentItem.id == content_id)
        .execution_options(populate_existing=True)
    )
    if item is None:
        raise ContentNotFound
    return item


def current_revision(item: ContentItem) -> ContentRevision:
    revision = next(
        (
            row
            for row in item.revisions
            if row.revision_number == item.current_revision_number
        ),
        None,
    )
    if revision is None:
        raise RuntimeError(f"Content item {item.id} has no current revision.")
    return revision


def ensure_editable(item: ContentItem, expected_revision_id: UUID) -> ContentRevision:
    if item.status not in EDITABLE_STATUSES:
        raise ContentNotEditable
    revision = current_revision(item)
    if revision.id != expected_revision_id:
        raise RevisionConflict
    return revision

def save_revision(
    session: Session,
    content_id: UUID,
    expected_revision_id: UUID,
    draft: DraftOutput,
    source: str,
    created_by: str | None,
) -> ContentItem:
    item = _load_item(session, content_id)
    current = ensure_editable(item, expected_revision_id)
    products = list(session.scalars(select(Product)))
    findings = validate_draft(item.channel, draft, products)
    product_skus, _ = products_mentioned(draft.body, products)
    next_number = current.revision_number + 1

    claim = session.execute(
        update(ContentItem)
        .where(
            ContentItem.id == content_id,
            ContentItem.current_revision_number == current.revision_number,
            ContentItem.status.in_(EDITABLE_STATUSES),
        )
        .values(
            current_revision_number=next_number,
            status="draft",
            approved_revision_number=None,
            scheduled_at=None,
            published_at=None,
            provider_post_id=None,
            attempt_count=0,
            next_retry_at=None,
        )
        .execution_options(synchronize_session=False)
    )
    if claim.rowcount != 1:
        session.rollback()
        raise RevisionConflict

    session.add(
        ContentRevision(
            content_item_id=content_id,
            revision_number=next_number,
            body=draft.body,
            subject=draft.subject,
            source=source,
            created_by=created_by,
            validation_findings=findings,
            product_skus=product_skus,
        )
    )
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise RevisionConflict from exc
    return _load_item(session, content_id)


def approve_revision(
    session: Session,
    content_id: UUID,
    expected_revision_id: UUID,
    approved_by: str,
) -> ContentItem:
    item = _load_item(session, content_id)
    revision = ensure_editable(item, expected_revision_id)
    if any(finding.get("severity") == "error" for finding in revision.validation_findings):
        raise ApprovalBlocked
    if item.status in {"approved", "scheduled"} and (
        item.approved_revision_number == revision.revision_number
    ):
        return item
    if item.status != "draft":
        raise ContentNotEditable

    claim = session.execute(
        update(ContentItem)
        .where(
            ContentItem.id == content_id,
            ContentItem.current_revision_number == revision.revision_number,
            ContentItem.status.in_(EDITABLE_STATUSES),
        )
        .values(
            status="approved",
            approved_revision_number=revision.revision_number,
            scheduled_at=None,
        )
        .execution_options(synchronize_session=False)
    )
    if claim.rowcount != 1:
        session.rollback()
        raise RevisionConflict
    revision.approved_at = datetime.now(timezone.utc)
    revision.approved_by = approved_by
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise RevisionConflict from exc
    return _load_item(session, content_id)
