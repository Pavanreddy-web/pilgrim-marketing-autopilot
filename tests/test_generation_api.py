from collections.abc import Generator
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.dependencies import get_db_session, get_generation_service
from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.models import ContentItem, ContentPillar, ContentRevision, GenerationRequest
from app.main import app
from app.providers.llm import DraftOutput, LLMError
from app.services.generation import GenerationService, _request_hash
from scripts.seed import seed_database
from pydantic import SecretStr


class FakeLLM:
    def __init__(
        self,
        fail_channels: set[str] | None = None,
        identical_body: bool = False,
        raise_once: set[str] | None = None,
    ) -> None:
        self.fail_channels = fail_channels or set()
        self.identical_body = identical_body
        self.raise_once = raise_once or set()
        self.raised: set[str] = set()
        self.calls: list[str] = []

    def generate_draft(self, system_prompt: str, user_prompt: str) -> DraftOutput:
        channel = user_prompt.splitlines()[0].removeprefix("Target channel: ")
        self.calls.append(channel)
        if channel in self.raise_once and channel not in self.raised:
            self.raised.add(channel)
            raise RuntimeError("simulated unexpected failure")
        if channel in self.fail_channels:
            raise LLMError("provider_timeout", f"{channel} generation timed out.")
        return DraftOutput(
            body=(
                "Try our crunchy snacks today."
                if self.identical_body
                else f"A fresh {channel} draft. Try our crunchy snacks today."
            ),
            subject="A snack for your day" if channel == "email" else None,
            product_skus=[],
        )


@pytest.fixture
def client() -> Generator[tuple[TestClient, sessionmaker[Session]], None, None]:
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

    fake_llm = FakeLLM()
    app.dependency_overrides[get_db_session] = override_db
    app.dependency_overrides[get_generation_service] = lambda: GenerationService(fake_llm)
    app.dependency_overrides[get_settings] = lambda: auth_settings
    with TestClient(app, base_url="https://testserver") as test_client:
        login = test_client.post(
            "/api/v1/auth/login",
            json={"email": "admin@example.test", "password": "test-admin-password"},
        )
        assert login.status_code == 200
        yield test_client, test_session
    app.dependency_overrides.clear()
    test_engine.dispose()


def test_duplicate_idempotency_key_returns_same_drafts(client) -> None:
    test_client, sessions = client
    payload = {"topic_id": "T01", "channels": ["telegram", "email"]}

    first = test_client.post(
        "/api/v1/content/generations",
        json=payload,
        headers={"Idempotency-Key": "weekly-topic-1"},
    )
    second = test_client.post(
        "/api/v1/content/generations",
        json=payload,
        headers={"Idempotency-Key": "weekly-topic-1"},
    )

    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["cached"] is True
    assert [row["content_id"] for row in first.json()["results"]] == [
        row["content_id"] for row in second.json()["results"]
    ]
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(ContentItem)) == 2
        assert session.scalar(select(func.count()).select_from(ContentRevision)) == 2


def test_idempotency_key_cannot_be_reused_for_another_payload(client) -> None:
    test_client, _ = client
    headers = {"Idempotency-Key": "reused-key"}

    first = test_client.post(
        "/api/v1/content/generations",
        json={"topic_id": "T01", "channels": ["email"]},
        headers=headers,
    )
    second = test_client.post(
        "/api/v1/content/generations",
        json={"topic_id": "T02", "channels": ["email"]},
        headers=headers,
    )

    assert first.status_code == 201
    assert second.status_code == 409


def test_partial_channel_failure_is_returned_and_success_is_saved(client) -> None:
    test_client, sessions = client
    app.dependency_overrides[get_generation_service] = lambda: GenerationService(
        FakeLLM(fail_channels={"email"})
    )

    response = test_client.post(
        "/api/v1/content/generations",
        json={"topic_id": "T01", "channels": ["telegram", "email"]},
        headers={"Idempotency-Key": "partial-key"},
    )

    assert response.status_code == 207
    assert response.json()["status"] == "partial"
    assert len(response.json()["results"]) == 1
    assert response.json()["failures"][0]["error_code"] == "provider_timeout"
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(ContentItem)) == 1


def test_topics_create_and_content_read_endpoints(client) -> None:
    test_client, _ = client

    topic_response = test_client.post(
        "/api/v1/topics",
        json={"title": "A new office snack idea", "pillar_id": "snack-moments"},
    )
    assert topic_response.status_code == 201
    assert topic_response.json()["source"] == "user"
    assert test_client.get("/api/v1/topics").status_code == 200

    generated = test_client.post(
        "/api/v1/content/generations",
        json={"topic_id": "T01", "channels": ["telegram"]},
    )
    content_id = generated.json()["results"][0]["content_id"]
    detail = test_client.get(f"/api/v1/content/{content_id}")
    listing = test_client.get("/api/v1/content")

    assert detail.status_code == 200
    assert detail.json()["channel"] == "telegram"
    assert listing.status_code == 200
    assert len(listing.json()) == 1


def test_unknown_topic_returns_not_found(client) -> None:
    test_client, _ = client

    response = test_client.post(
        "/api/v1/content/generations",
        json={"topic_id": "missing", "channels": ["email"]},
    )

    assert response.status_code == 404


def test_identical_cross_channel_copy_is_flagged(client) -> None:
    test_client, _ = client
    app.dependency_overrides[get_generation_service] = lambda: GenerationService(
        FakeLLM(identical_body=True)
    )

    response = test_client.post(
        "/api/v1/content/generations",
        json={"topic_id": "T01", "channels": ["telegram", "email"]},
    )

    assert response.status_code == 201
    assert "DUPLICATE_CHANNEL_COPY" in {
        finding["code"]
        for finding in response.json()["results"][1]["validation_findings"]
    }


def test_unexpected_error_marks_idempotency_request_retryable(client) -> None:
    _, sessions = client
    fake_llm = FakeLLM(raise_once={"telegram"})
    service = GenerationService(fake_llm)

    with sessions() as session, pytest.raises(RuntimeError):
        service.generate(session, "T01", ["telegram"], "recoverable-key")

    with sessions() as session:
        request = session.get(GenerationRequest, "recoverable-key")
        assert request is not None
        assert request.status == "failed"
        assert request.result_json["retryable"] is True

    with sessions() as session:
        result = service.generate(session, "T01", ["telegram"], "recoverable-key")
        assert result["status"] == "succeeded"

    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(ContentItem)) == 1


def test_stale_processing_request_can_be_reclaimed(client) -> None:
    _, sessions = client
    request_key = "stale-request"
    channels = ["telegram"]
    with sessions() as session:
        session.add(
            GenerationRequest(
                idempotency_key=request_key,
                request_hash=_request_hash("T01", channels),
                status="processing",
                result_json={"status": "processing", "results": [], "failures": []},
                updated_at=datetime.now(timezone.utc) - timedelta(minutes=20),
            )
        )
        session.commit()

    with sessions() as session:
        result = GenerationService(FakeLLM()).generate(
            session, "T01", channels, request_key
        )

    assert result["status"] == "succeeded"
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(ContentItem)) == 1

