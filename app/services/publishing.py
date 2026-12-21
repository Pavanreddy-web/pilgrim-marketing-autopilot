from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session, selectinload

from app.db.models import ContentItem, ContentRevision, PublishAttempt

SUPPORTED_PUBLISH_CHANNELS = {"telegram", "email"}
class PublishContentNotFound(Exception):
    pass


class PublishConflict(Exception):
    pass


class RevisionNotApproved(Exception):
    pass


class UnsupportedPublishChannel(Exception):
    pass


class AmbiguousPublishConfirmationRequired(Exception):
    pass


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def load_item(session: Session, content_id: UUID) -> ContentItem:
    item = session.scalar(
        select(ContentItem)
        .options(selectinload(ContentItem.revisions))
        .where(ContentItem.id == content_id)
        .execution_options(populate_existing=True)
    )
    if item is None:
        raise PublishContentNotFound
    return item


def _approved_revision(
    item: ContentItem,
    expected_revision_id: UUID,
    require_supported_channel: bool = True,
) -> ContentRevision:
    revision = next(
        (
            row
            for row in item.revisions
            if row.revision_number == item.current_revision_number
        ),
        None,
    )
    if revision is None:
        raise PublishConflict
    if revision.id != expected_revision_id:
        raise PublishConflict
    if (
        item.approved_revision_number != item.current_revision_number
        or revision.approved_at is None
    ):
        raise RevisionNotApproved
    if require_supported_channel and item.channel not in SUPPORTED_PUBLISH_CHANNELS:
        raise UnsupportedPublishChannel
    return revision


def _update_state(
    session: Session,
    item: ContentItem,
    values: dict[str, object],
    allowed_statuses: tuple[str, ...],
) -> ContentItem:
    changed = session.execute(
        update(ContentItem)
        .where(
            ContentItem.id == item.id,
            ContentItem.current_revision_number == item.current_revision_number,
            ContentItem.approved_revision_number == item.current_revision_number,
            ContentItem.status.in_(allowed_statuses),
        )
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    if changed.rowcount != 1:
        session.rollback()
        raise PublishConflict
    session.commit()
    return load_item(session, item.id)


def schedule_content(
    session: Session,
    content_id: UUID,
    expected_revision_id: UUID,
    scheduled_at: datetime,
    now: datetime | None = None,
) -> tuple[ContentItem, bool]:
    now = _as_utc(now or datetime.now(timezone.utc))
    scheduled_at = _as_utc(scheduled_at)
    item = load_item(session, content_id)
    _approved_revision(item, expected_revision_id)

    if item.status == "scheduled":
        if item.scheduled_at and _as_utc(item.scheduled_at) == scheduled_at:
            return item, False
        raise PublishConflict
    if item.status in {"publishing", "published"}:
        return item, False
    if scheduled_at <= now:
        raise ValueError("Scheduled time must be in the future.")
    if item.status != "approved":
        raise PublishConflict
    try:
        updated = _update_state(
            session,
            item,
            {
                "status": "scheduled",
                "scheduled_at": scheduled_at,
                "next_retry_at": None,
            },
            ("approved",),
        )
    except PublishConflict:
        current = load_item(session, content_id)
        _approved_revision(current, expected_revision_id)
        if current.status in {"publishing", "published"} or (
            current.status == "scheduled"
            and current.scheduled_at
            and _as_utc(current.scheduled_at) == scheduled_at
        ):
            return current, False
        raise
    return updated, True


def publish_now(
    session: Session,
    content_id: UUID,
    expected_revision_id: UUID,
    now: datetime | None = None,
) -> tuple[ContentItem, bool]:
    now = _as_utc(now or datetime.now(timezone.utc))
    item = load_item(session, content_id)
    _approved_revision(item, expected_revision_id)
    if item.status in {"publishing", "published"}:
        return item, False
    if item.status == "scheduled":
        if item.scheduled_at and _as_utc(item.scheduled_at) <= now:
            return item, False
        try:
            updated = _update_state(
                session,
                item,
                {"scheduled_at": now, "next_retry_at": None},
                ("scheduled",),
            )
        except PublishConflict:
            current = load_item(session, content_id)
            _approved_revision(current, expected_revision_id)
            if current.status in {"publishing", "published"} or (
                current.status == "scheduled"
                and current.scheduled_at
                and _as_utc(current.scheduled_at) <= now
            ):
                return current, False
            raise
        return updated, True
    if item.status != "approved":
        raise PublishConflict
    try:
        updated = _update_state(
            session,
            item,
            {
                "status": "scheduled",
                "scheduled_at": now,
                "next_retry_at": None,
            },
            ("approved",),
        )
    except PublishConflict:
        current = load_item(session, content_id)
        _approved_revision(current, expected_revision_id)
        if current.status in {"publishing", "published"} or (
            current.status == "scheduled"
            and current.scheduled_at
            and _as_utc(current.scheduled_at) <= now
        ):
            return current, False
        raise
    return updated, True


def retry_content(
    session: Session,
    content_id: UUID,
    expected_revision_id: UUID,
    confirm_ambiguous: bool = False,
    now: datetime | None = None,
) -> tuple[ContentItem, bool]:
    now = _as_utc(now or datetime.now(timezone.utc))
    item = load_item(session, content_id)
    _approved_revision(item, expected_revision_id)
    if item.status in {"scheduled", "publishing", "published"}:
        return item, False
    if item.status != "failed":
        raise PublishConflict

    latest_attempt = session.scalar(
        select(PublishAttempt)
        .where(
            PublishAttempt.content_item_id == content_id,
            PublishAttempt.content_revision_id == expected_revision_id,
        )
        .order_by(PublishAttempt.attempt_number.desc())
        .limit(1)
    )
    if latest_attempt and latest_attempt.status == "ambiguous" and not confirm_ambiguous:
        raise AmbiguousPublishConfirmationRequired
    try:
        updated = _update_state(
            session,
            item,
            {
                "status": "scheduled",
                "scheduled_at": now,
                "next_retry_at": now,
            },
            ("failed",),
        )
    except PublishConflict:
        current = load_item(session, content_id)
        _approved_revision(current, expected_revision_id)
        if current.status in {"scheduled", "publishing", "published"}:
            return current, False
        raise
    return updated, True


def cancel_scheduled(
    session: Session,
    content_id: UUID,
    expected_revision_id: UUID,
) -> tuple[ContentItem, bool]:
    item = load_item(session, content_id)
    _approved_revision(item, expected_revision_id, require_supported_channel=False)
    if item.status == "cancelled":
        return item, False
    if item.status != "scheduled":
        raise PublishConflict
    try:
        updated = _update_state(
            session,
            item,
            {
                "status": "cancelled",
                "scheduled_at": None,
                "next_retry_at": None,
            },
            ("scheduled",),
        )
    except PublishConflict:
        current = load_item(session, content_id)
        _approved_revision(current, expected_revision_id, require_supported_channel=False)
        if current.status == "cancelled":
            return current, False
        raise
    return updated, True
