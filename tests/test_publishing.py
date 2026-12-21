from collections.abc import Generator
from datetime import datetime, timedelta, timezone
import json
import threading
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.dependencies import get_db_session, get_generation_service
from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.models import ContentItem, ContentRevision, PerformanceMetric, PublishAttempt
import app.main as main
from app.main import app
from app.providers.email import ResendPublisher
from app.providers.publishing import PublishReceipt
from app.providers.telegram import TelegramPublisher
from app.providers.llm import DraftOutput
from app.services.generation import GenerationService
from app.worker import MAX_RETRY_DELAY_SECONDS, PublishingWorker, retry_delay
from scripts.seed import seed_database


class ReviewLLM:
    def generate_draft(self, system_prompt: str, user_prompt: str) -> DraftOutput:
        return DraftOutput(
            body="A clear email update. Try our crunchy snacks today.",
            subject="A snack for your day",
            product_skus=[],
        )


class SuccessPublisher:
    def __init__(self) -> None:
        self.calls = 0

    def publish(self, body: str, subject: str | None = None) -> PublishReceipt:
        self.calls += 1
        return PublishReceipt("provider-message-1", 200)


@pytest.fixture
def publish_client() -> Generator[tuple[TestClient, sessionmaker[Session]], None, None]:
    test_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(test_engine)
    test_session = sessionmaker(bind=test_engine, expire_on_commit=False)
    seed_database(test_engine)
    auth_settings = Settings(
        _env_file=None,
        app_env="production",
        admin_email="admin@example.test",
        admin_password=SecretStr("test-admin-password"),
        session_secret=SecretStr("test-session-secret-" * 3),
    )

    def override_db() -> Generator[Session, None, None]:
        session = test_session()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db_session] = override_db
    app.dependency_overrides[get_generation_service] = lambda: GenerationService(ReviewLLM())
    app.dependency_overrides[get_settings] = lambda: auth_settings
    with TestClient(app, base_url="https://testserver") as test_client:
        response = test_client.post(
            "/api/v1/auth/login",
            json={"email": "admin@example.test", "password": "test-admin-password"},
        )
        assert response.status_code == 200
        yield test_client, test_session
    app.dependency_overrides.clear()
    test_engine.dispose()


def _create_approved_content(client: TestClient, channel: str) -> tuple[str, str]:
    response = client.post(
        "/api/v1/content/generations",
        json={"topic_id": "T01", "channels": [channel]},
    )
    assert response.status_code == 201
    content_id = response.json()["results"][0]["content_id"]
    revision_id = client.get(f"/api/v1/content/{content_id}").json()[
        "current_revision_id"
    ]
    approved = client.post(
        f"/api/v1/content/{content_id}/approve",
        json={"expected_revision_id": revision_id},
    )
    assert approved.status_code == 200
    return content_id, revision_id


def _create_approved_email(client: TestClient) -> tuple[str, str]:
    return _create_approved_content(client, "email")


def _publish_settings(**values: Any) -> Settings:
    settings: dict[str, Any] = {
        "_env_file": None,
        "telegram_bot_token": SecretStr("test-telegram-token"),
        "telegram_chat_id": "-100123",
        "email_provider": "resend",
        "resend_api_key": SecretStr("test-resend-key"),
        "email_from": "Pilgrim Test <test@example.test>",
        "email_test_recipient": "recipient@example.test",
        "publish_timeout_seconds": 1,
        "max_publish_retries": 2,
    }
    settings.update(values)
    return Settings(**settings)


def _queue_now(client: TestClient, content_id: str, revision_id: str) -> None:
    response = client.post(
        f"/api/v1/content/{content_id}/publish",
        json={"expected_revision_id": revision_id},
    )
    assert response.status_code == 202


def test_telegram_publisher_sends_and_returns_provider_message_id() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url == (
            "https://api.telegram.org/bottest-telegram-token/sendMessage"
        )
        assert json.loads(request.read()) == {
            "chat_id": "-100123",
            "text": "A reviewed post.",
        }
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 321}})

    publisher = TelegramPublisher(
        _publish_settings(),
        transport=httpx.MockTransport(handler),
    )

    receipt = publisher.publish("A reviewed post.")

    assert receipt.provider_message_id == "321"
    assert receipt.status_code == 200


def test_telegram_success_response_completes_worker_publish(publish_client) -> None:
    client, sessions = publish_client
    content_id, revision_id = _create_approved_content(client, "telegram")
    _queue_now(client, content_id, revision_id)
    settings = _publish_settings()
    telegram = TelegramPublisher(
        settings,
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                200, json={"ok": True, "result": {"message_id": 321}}
            )
        ),
    )
    worker = PublishingWorker(
        settings,
        sessions,
        publishers={"telegram": telegram},
        clock=lambda: datetime.now(timezone.utc) + timedelta(seconds=1),
    )

    assert worker.run_once() is True
    with sessions() as session:
        item = session.get(ContentItem, UUID(content_id))
        attempt = session.scalar(select(PublishAttempt))
        assert item is not None and item.status == "published"
        assert attempt is not None
        assert attempt.status == "succeeded"
        assert attempt.provider_post_id == "321"


def test_unexpected_provider_error_logs_reason_without_token(
    publish_client, caplog
) -> None:
    client, sessions = publish_client
    content_id, revision_id = _create_approved_content(client, "telegram")
    _queue_now(client, content_id, revision_id)
    settings = _publish_settings()

    class BrokenPublisher:
        def publish(self, body: str, subject: str | None = None) -> PublishReceipt:
            raise RuntimeError(
                "TLS setup failed for "
                "https://api.telegram.org/bottest-telegram-token/sendMessage"
            )

    worker = PublishingWorker(
        settings,
        sessions,
        publishers={"telegram": BrokenPublisher()},
        clock=lambda: datetime.now(timezone.utc) + timedelta(seconds=1),
    )

    with caplog.at_level("ERROR", logger="app.worker"):
        assert worker.run_once() is True

    assert "TLS setup failed" in caplog.text
    assert "RuntimeError" in caplog.text
    assert "test-telegram-token" not in caplog.text
    assert "[REDACTED]" in caplog.text
    with sessions() as session:
        attempt = session.scalar(select(PublishAttempt))
        assert attempt is not None
        assert attempt.status == "ambiguous"
        assert attempt.error_code == "unexpected_provider_error"


def test_resend_publisher_sends_only_to_test_recipient_and_returns_id() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url == "https://api.resend.com/emails"
        assert request.headers["Authorization"] == "Bearer test-resend-key"
        payload = json.loads(request.read())
        assert payload == {
            "from": "Pilgrim Test <test@example.test>",
            "to": ["recipient@example.test"],
            "subject": "Reviewed subject",
            "text": "Reviewed body.",
        }
        return httpx.Response(200, json={"id": "email-test-123"})

    publisher = ResendPublisher(
        _publish_settings(),
        transport=httpx.MockTransport(handler),
    )

    receipt = publisher.publish("Reviewed body.", "Reviewed subject")

    assert receipt.provider_message_id == "email-test-123"
    assert receipt.status_code == 200


def test_past_schedule_is_rejected_and_same_schedule_is_idempotent(publish_client) -> None:
    client, _ = publish_client
    content_id, revision_id = _create_approved_email(client)

    past = client.post(
        f"/api/v1/content/{content_id}/schedule",
        json={
            "expected_revision_id": revision_id,
            "scheduled_at": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),
        },
    )
    future_time = datetime.now(timezone.utc) + timedelta(hours=1)
    payload = {
        "expected_revision_id": revision_id,
        "scheduled_at": future_time.isoformat(),
    }
    first = client.post(f"/api/v1/content/{content_id}/schedule", json=payload)
    duplicate = client.post(f"/api/v1/content/{content_id}/schedule", json=payload)

    assert past.status_code == 422
    assert first.status_code == 201
    assert duplicate.status_code == 200
    assert duplicate.json()["status"] == "scheduled"


def test_duplicate_publish_clicks_create_only_one_provider_attempt(publish_client) -> None:
    client, sessions = publish_client
    content_id, revision_id = _create_approved_email(client)
    first = client.post(
        f"/api/v1/content/{content_id}/publish",
        json={"expected_revision_id": revision_id},
    )
    duplicate = client.post(
        f"/api/v1/content/{content_id}/publish",
        json={"expected_revision_id": revision_id},
    )
    publisher = SuccessPublisher()
    worker = PublishingWorker(
        _publish_settings(),
        sessions,
        publishers={"email": publisher},
        clock=lambda: datetime.now(timezone.utc) + timedelta(seconds=1),
    )

    assert first.status_code == 202
    assert duplicate.status_code == 200
    assert worker.run_once() is True
    assert worker.run_once() is False
    assert publisher.calls == 1
    with sessions() as session:
        item = session.get(ContentItem, UUID(content_id))
        attempts = session.scalar(select(func.count()).select_from(PublishAttempt))
        assert item is not None and item.status == "published"
        assert attempts == 1
    history = client.get(f"/api/v1/content/{content_id}/attempts")
    assert history.status_code == 200
    assert history.json()[0]["content_revision_id"] == revision_id


def test_scheduled_content_can_be_cancelled_idempotently(publish_client) -> None:
    client, _ = publish_client
    content_id, revision_id = _create_approved_email(client)
    scheduled = client.post(
        f"/api/v1/content/{content_id}/schedule",
        json={
            "expected_revision_id": revision_id,
            "scheduled_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        },
    )
    repeated_approval = client.post(
        f"/api/v1/content/{content_id}/approve",
        json={"expected_revision_id": revision_id},
    )
    detail = client.get(f"/content/{content_id}")
    first = client.post(
        f"/api/v1/content/{content_id}/cancel",
        json={"expected_revision_id": revision_id},
    )
    duplicate = client.post(
        f"/api/v1/content/{content_id}/cancel",
        json={"expected_revision_id": revision_id},
    )

    assert scheduled.status_code == 201
    assert repeated_approval.status_code == 200
    assert repeated_approval.json()["status"] == "scheduled"
    assert detail.status_code == 200 and "Publish attempt history" in detail.text
    assert first.status_code == 200 and first.json()["status"] == "cancelled"
    assert duplicate.status_code == 200 and duplicate.json()["status"] == "cancelled"


def test_permanent_401_is_not_retried(publish_client) -> None:
    client, sessions = publish_client
    content_id, revision_id = _create_approved_email(client)
    _queue_now(client, content_id, revision_id)
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(401, json={"message": "unauthorized"})

    worker = PublishingWorker(
        _publish_settings(),
        sessions,
        publishers={
            "email": ResendPublisher(
                _publish_settings(), httpx.MockTransport(handler)
            )
        },
        clock=lambda: datetime.now(timezone.utc) + timedelta(seconds=1),
    )

    worker.run_once()
    worker.run_once()

    assert calls == 1
    with sessions() as session:
        attempt = session.scalar(select(PublishAttempt))
        item = session.get(ContentItem, UUID(content_id))
        assert attempt is not None and attempt.status == "permanent"
        assert attempt.provider_status_code == 401
        assert item is not None and item.status == "failed"


def test_429_and_500_retries_respect_delay_and_stop_after_success(publish_client) -> None:
    client, sessions = publish_client
    content_id, revision_id = _create_approved_email(client)
    _queue_now(client, content_id, revision_id)
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": "2"})
        if calls == 2:
            return httpx.Response(500)
        return httpx.Response(200, json={"id": "sent-after-retry"})

    current_time = [datetime.now(timezone.utc) + timedelta(seconds=1)]
    worker = PublishingWorker(
        _publish_settings(max_publish_retries=2),
        sessions,
        publishers={
            "email": ResendPublisher(
                _publish_settings(max_publish_retries=2),
                httpx.MockTransport(handler),
            )
        },
        random_value=lambda low, high: high,
        clock=lambda: current_time[0],
    )

    worker.run_once()
    with sessions() as session:
        first_attempt = session.scalar(
            select(PublishAttempt).order_by(PublishAttempt.attempt_number)
        )
        assert first_attempt is not None and first_attempt.status == "retryable"
        assert first_attempt.retry_at is not None
        retry_at = first_attempt.retry_at.replace(tzinfo=timezone.utc)
        assert (retry_at - current_time[0]).total_seconds() >= 2
    assert worker.run_once() is False
    current_time[0] += timedelta(seconds=3)
    worker.run_once()
    current_time[0] += timedelta(seconds=3)
    worker.run_once()

    assert calls == 3
    with sessions() as session:
        item = session.get(ContentItem, UUID(content_id))
        assert item is not None and item.status == "published"
        assert session.scalar(select(func.count()).select_from(PublishAttempt)) == 3


def test_read_timeout_is_ambiguous_and_never_automatically_retried(publish_client) -> None:
    client, sessions = publish_client
    content_id, revision_id = _create_approved_email(client)
    _queue_now(client, content_id, revision_id)
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("response body timed out")

    worker = PublishingWorker(
        _publish_settings(),
        sessions,
        publishers={
            "email": ResendPublisher(
                _publish_settings(), httpx.MockTransport(handler)
            )
        },
        clock=lambda: datetime.now(timezone.utc) + timedelta(seconds=1),
    )

    worker.run_once()
    worker.run_once()

    assert calls == 1
    with sessions() as session:
        attempt = session.scalar(select(PublishAttempt))
        item = session.get(ContentItem, UUID(content_id))
        assert attempt is not None and attempt.status == "ambiguous"
        assert item is not None and item.status == "failed"
    retry = client.post(
        f"/api/v1/content/{content_id}/retry",
        json={"expected_revision_id": revision_id},
    )
    assert retry.status_code == 409
    confirmed = client.post(
        f"/api/v1/content/{content_id}/retry",
        json={
            "expected_revision_id": revision_id,
            "confirm_ambiguous": True,
        },
    )
    assert confirmed.status_code == 202
    assert confirmed.json()["status"] == "scheduled"


def test_retry_delay_is_bounded_even_for_large_retry_after() -> None:
    assert retry_delay(20, retry_after=100_000, random_value=lambda low, high: high) == (
        MAX_RETRY_DELAY_SECONDS
    )


def test_analytics_returns_only_stored_metrics(publish_client) -> None:
    client, sessions = publish_client
    content_id, _ = _create_approved_email(client)
    captured_at = datetime.now(timezone.utc)
    with sessions() as session:
        session.add(
            PerformanceMetric(
                content_item_id=UUID(content_id),
                source="test-provider",
                captured_at=captured_at,
                metrics={"impressions": 17, "clicks": 2},
            )
        )
        session.commit()

    response = client.get("/api/v1/analytics")

    assert response.status_code == 200
    assert len(response.json()) == 1
    assert response.json()[0]["source"] == "test-provider"
    assert response.json()[0]["metrics"] == {"impressions": 17, "clicks": 2}


def test_in_process_worker_starts_and_stops_with_app_lifespan(monkeypatch) -> None:
    started = threading.Event()
    stopped = threading.Event()
    settings = Settings(
        _env_file=None,
        run_worker_in_process=True,
        publish_timeout_seconds=1,
        worker_poll_seconds=1,
    )

    def fake_run_forever(self: PublishingWorker, stop_event: threading.Event) -> None:
        started.set()
        stop_event.wait(2)
        stopped.set()

    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(PublishingWorker, "run_forever", fake_run_forever)
    with TestClient(app):
        assert started.wait(1)

    assert stopped.wait(1)


def test_abandoned_processing_attempt_is_reconciled_as_ambiguous(publish_client) -> None:
    client, sessions = publish_client
    content_id, revision_id = _create_approved_email(client)
    item_id = UUID(content_id)
    now = datetime.now(timezone.utc)
    with sessions() as session:
        item = session.get(ContentItem, item_id)
        revision = session.get(ContentRevision, UUID(revision_id))
        assert item is not None and revision is not None
        item.status = "publishing"
        item.attempt_count = 1
        session.add(
            PublishAttempt(
                content_item_id=item_id,
                content_revision_id=revision.id,
                revision_number=revision.revision_number,
                idempotency_key=f"publish:{item_id}:{revision.id}:1",
                attempt_number=1,
                status="processing",
                started_at=now - timedelta(minutes=5),
            )
        )
        session.commit()

    publisher = SuccessPublisher()
    worker = PublishingWorker(
        _publish_settings(publish_timeout_seconds=1),
        sessions,
        publishers={"email": publisher},
        clock=lambda: now,
    )

    assert worker.run_once() is True
    assert publisher.calls == 0
    with sessions() as session:
        attempt = session.scalar(select(PublishAttempt))
        item = session.get(ContentItem, item_id)
        assert attempt is not None and attempt.status == "ambiguous"
        assert item is not None and item.status == "failed"
