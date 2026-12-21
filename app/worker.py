import logging
import random
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Protocol
from uuid import UUID

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session, selectinload, sessionmaker

from app.core.config import Settings, get_settings
from app.db.models import ContentItem, ContentRevision, PublishAttempt
from app.db.session import SessionLocal
from app.providers.email import ResendPublisher
from app.providers.publishing import PublishError, PublishReceipt
from app.providers.telegram import TelegramPublisher

logger = logging.getLogger(__name__)
MAX_RETRY_DELAY_SECONDS = 900
AMBIGUOUS_RECOVERY_GRACE_SECONDS = 30


class Publisher(Protocol):
    def publish(self, body: str, subject: str | None = None) -> PublishReceipt: ...


@dataclass(frozen=True)
class PublishJob:
    content_item_id: UUID
    content_revision_id: UUID
    revision_number: int
    channel: str
    body: str
    subject: str | None
    attempt_id: UUID
    attempt_number: int
    idempotency_key: str


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _safe_exception_message(exc: Exception, settings: Settings) -> str:
    message = str(exc) or "(no exception message)"
    for credential in (
        settings.telegram_bot_token,
        settings.resend_api_key,
        settings.brevo_api_key,
    ):
        secret = credential.get_secret_value()
        if secret:
            message = message.replace(secret, "[REDACTED]")
    return " ".join(message.split())[:500]


def retry_delay(
    attempt_number: int,
    retry_after: float | None = None,
    random_value: Callable[[float, float], float] = random.uniform,
) -> float:
    exponential_cap = min(2 ** max(0, attempt_number - 1), 300)
    jittered = random_value(0, exponential_cap)
    delay = max(jittered, retry_after or 0)
    return min(delay, MAX_RETRY_DELAY_SECONDS)


class PublishingWorker:
    def __init__(
        self,
        settings: Settings | None = None,
        session_factory: sessionmaker[Session] = SessionLocal,
        publishers: dict[str, Publisher] | None = None,
        random_value: Callable[[float, float], float] = random.uniform,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self.settings = settings or get_settings()
        self.session_factory = session_factory
        self.publishers = (
            publishers
            if publishers is not None
            else {
                "telegram": TelegramPublisher(self.settings),
                "email": ResendPublisher(self.settings),
            }
        )
        self.random_value = random_value
        self.clock = clock

    def run_once(self) -> bool:
        now = self.clock()
        recovered = self._recover_interrupted(now)
        job = self._claim_due(now)
        if job is None:
            return recovered

        publisher = self.publishers.get(job.channel)
        if publisher is None:
            self._finish_failure(
                job,
                PublishError(
                    "permanent",
                    "unsupported_channel",
                    "No publishing adapter is configured for this channel.",
                ),
            )
            return True

        try:
            receipt = publisher.publish(job.body, job.subject)
        except PublishError as exc:
            self._finish_failure(job, exc)
        except Exception as exc:
            # Unknown transport failures may happen after a provider accepted the request.
            logger.error(
                "Unexpected %s publisher error (%s): %s; marking the attempt ambiguous.",
                job.channel,
                type(exc).__name__,
                _safe_exception_message(exc, self.settings),
            )
            self._finish_failure(
                job,
                PublishError(
                    "ambiguous",
                    "unexpected_provider_error",
                    "The provider outcome is uncertain; reconcile before retrying.",
                ),
            )
        else:
            self._finish_success(job, receipt)
        return True

    def run_forever(self, stop_event: threading.Event) -> None:
        while not stop_event.is_set():
            try:
                worked = self.run_once()
            except Exception as exc:
                logger.error("Publishing worker iteration failed: %s", type(exc).__name__)
                worked = False
            if not worked:
                stop_event.wait(self.settings.worker_poll_seconds)

    def _claim_due(self, now: datetime) -> PublishJob | None:
        with self.session_factory() as session:
            candidate_id = (
                select(ContentItem.id)
                .where(
                    ContentItem.status == "scheduled",
                    ContentItem.scheduled_at <= now,
                    or_(
                        ContentItem.next_retry_at.is_(None),
                        ContentItem.next_retry_at <= now,
                    ),
                )
                .order_by(ContentItem.scheduled_at, ContentItem.created_at)
                .limit(1)
                .scalar_subquery()
            )
            claimed = session.execute(
                update(ContentItem)
                .where(
                    ContentItem.id == candidate_id,
                    ContentItem.status == "scheduled",
                    ContentItem.scheduled_at <= now,
                )
                .values(
                    status="publishing",
                    attempt_count=ContentItem.attempt_count + 1,
                )
                .returning(ContentItem.id, ContentItem.attempt_count)
            ).first()
            if claimed is None:
                session.rollback()
                return None

            content_id, attempt_number = claimed
            item = session.scalar(
                select(ContentItem)
                .options(selectinload(ContentItem.revisions))
                .where(ContentItem.id == content_id)
            )
            if item is None:
                session.rollback()
                return None
            revision = next(
                (
                    row
                    for row in item.revisions
                    if row.revision_number == item.current_revision_number
                ),
                None,
            )
            if (
                revision is None
                or item.approved_revision_number != item.current_revision_number
                or revision.approved_at is None
            ):
                item.status = "failed"
                item.scheduled_at = None
                item.next_retry_at = None
                session.commit()
                logger.error(
                    "Content %s was scheduled without an approved current revision.",
                    content_id,
                )
                return None

            idempotency_key = (
                f"publish:{item.id}:{revision.id}:{attempt_number}"
            )
            attempt = PublishAttempt(
                content_item_id=item.id,
                content_revision_id=revision.id,
                revision_number=revision.revision_number,
                idempotency_key=idempotency_key,
                attempt_number=attempt_number,
                status="processing",
                started_at=now,
            )
            session.add(attempt)
            session.commit()
            return PublishJob(
                content_item_id=item.id,
                content_revision_id=revision.id,
                revision_number=revision.revision_number,
                channel=item.channel,
                body=revision.body,
                subject=revision.subject,
                attempt_id=attempt.id,
                attempt_number=attempt_number,
                idempotency_key=idempotency_key,
            )

    def _finish_success(self, job: PublishJob, receipt: PublishReceipt) -> None:
        completed_at = self.clock()
        with self.session_factory() as session:
            attempt = session.get(PublishAttempt, job.attempt_id)
            item = session.get(ContentItem, job.content_item_id)
            if attempt is None or item is None or attempt.status != "processing":
                return
            attempt.status = "succeeded"
            attempt.provider_status_code = receipt.status_code
            attempt.provider_post_id = receipt.provider_message_id
            attempt.completed_at = completed_at
            item.status = "published"
            item.provider_post_id = receipt.provider_message_id
            item.published_at = completed_at
            item.scheduled_at = None
            item.next_retry_at = None
            session.commit()

    def _finish_failure(self, job: PublishJob, error: PublishError) -> None:
        completed_at = self.clock()
        retry_at: datetime | None = None
        retryable = (
            error.kind == "retryable"
            and job.attempt_number <= self.settings.max_publish_retries
        )
        if retryable:
            delay = retry_delay(
                job.attempt_number,
                error.retry_after,
                self.random_value,
            )
            retry_at = completed_at + timedelta(seconds=delay)

        with self.session_factory() as session:
            attempt = session.get(PublishAttempt, job.attempt_id)
            item = session.get(ContentItem, job.content_item_id)
            if attempt is None or item is None or attempt.status != "processing":
                return
            attempt.status = "retryable" if retryable else error.kind
            attempt.provider_status_code = error.status_code
            attempt.error_code = error.code
            attempt.retry_at = retry_at
            attempt.completed_at = completed_at
            if retryable:
                item.status = "scheduled"
                item.scheduled_at = retry_at
                item.next_retry_at = retry_at
            else:
                item.status = "failed"
                item.scheduled_at = None
                item.next_retry_at = None
            session.commit()

    def _recover_interrupted(self, now: datetime) -> bool:
        stale_before = now - timedelta(
            seconds=self.settings.publish_timeout_seconds
            + AMBIGUOUS_RECOVERY_GRACE_SECONDS
        )
        with self.session_factory() as session:
            attempts = list(
                session.scalars(
                    select(PublishAttempt).where(
                        PublishAttempt.status == "processing",
                        PublishAttempt.started_at < stale_before,
                    )
                )
            )
            for attempt in attempts:
                attempt.status = "ambiguous"
                attempt.error_code = "worker_interrupted"
                attempt.completed_at = now
                item = session.get(ContentItem, attempt.content_item_id)
                if (
                    item is not None
                    and item.status == "publishing"
                    and item.current_revision_number == attempt.revision_number
                ):
                    item.status = "failed"
                    item.scheduled_at = None
                    item.next_retry_at = None
            if attempts:
                session.commit()
            return bool(attempts)


if __name__ == "__main__":
    PublishingWorker().run_forever(threading.Event())
