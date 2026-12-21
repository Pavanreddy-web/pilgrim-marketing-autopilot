import csv
import io
from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.dependencies import get_db_session, get_generation_service
from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.models import ContentItem, ContentRevision
from app.main import app
from app.providers.llm import DraftOutput
from app.services.generation import GenerationService
from scripts.seed import seed_database


class ReviewLLM:
    def generate_draft(self, system_prompt: str, user_prompt: str) -> DraftOutput:
        channel = user_prompt.splitlines()[0].removeprefix("Target channel: ")
        return DraftOutput(
            body=f"A fresh {channel} draft. Try our crunchy snacks today.",
            subject="A snack for your day" if channel == "email" else None,
            product_skus=[],
        )


class UnsafeReviewLLM(ReviewLLM):
    def generate_draft(self, system_prompt: str, user_prompt: str) -> DraftOutput:
        return DraftOutput(
            body="A miracle cure for diabetes.",
            subject="A snack for your day",
            product_skus=[],
        )


@pytest.fixture
def review_client() -> Generator[tuple[TestClient, sessionmaker[Session]], None, None]:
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


def _generate_email(client: TestClient) -> tuple[str, str]:
    response = client.post(
        "/api/v1/content/generations",
        json={"topic_id": "T01", "channels": ["email"]},
    )
    assert response.status_code == 201
    content_id = response.json()["results"][0]["content_id"]
    content = client.get(f"/api/v1/content/{content_id}").json()
    return content_id, content["current_revision_id"]


def test_unauthenticated_dashboard_redirects_to_login(review_client) -> None:
    client, _ = review_client
    client.cookies.clear()

    response = client.get("/", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert client.get("/login").status_code == 200


def test_authenticated_dashboard_and_content_review_render(review_client) -> None:
    client, _ = review_client
    content_id, _ = _generate_email(client)

    dashboard = client.get("/")
    detail = client.get(f"/content/{content_id}")

    assert dashboard.status_code == 200
    assert "Total topics" in dashboard.text
    assert "Generate drafts" in dashboard.text
    assert "htmx.org" in dashboard.text
    assert detail.status_code == 200
    assert "Revision history" in detail.text
    assert "Edit draft" in detail.text


def test_editing_approved_content_creates_revision_and_clears_approval(
    review_client,
) -> None:
    client, _ = review_client
    content_id, revision_id = _generate_email(client)
    approved = client.post(
        f"/api/v1/content/{content_id}/approve",
        json={"expected_revision_id": revision_id},
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"

    edited = client.patch(
        f"/api/v1/content/{content_id}",
        json={
            "expected_revision_id": revision_id,
            "body": "Bajra Jaggery Cookies are sugar-free.",
            "subject": "An updated snack note",
        },
    )

    assert edited.status_code == 200
    assert edited.json()["current_revision_number"] == 2
    assert edited.json()["current_revision_id"] != revision_id
    assert edited.json()["status"] == "draft"
    assert edited.json()["approved_revision_number"] is None
    assert "UNSUPPORTED_SUGAR_FREE_CLAIM" in {
        finding["code"] for finding in edited.json()["validation_findings"]
    }
    stale_approval = client.post(
        f"/api/v1/content/{content_id}/approve",
        json={"expected_revision_id": revision_id},
    )
    assert stale_approval.status_code == 409


def test_regenerating_approved_content_clears_approval(review_client) -> None:
    client, _ = review_client
    content_id, revision_id = _generate_email(client)
    approved = client.post(
        f"/api/v1/content/{content_id}/approve",
        json={"expected_revision_id": revision_id},
    )
    assert approved.status_code == 200

    regenerated = client.post(
        f"/api/v1/content/{content_id}/regenerate",
        json={"expected_revision_id": revision_id},
    )

    assert regenerated.status_code == 200
    assert regenerated.json()["current_revision_number"] == 2
    assert regenerated.json()["current_revision_id"] != revision_id
    assert regenerated.json()["status"] == "draft"
    assert regenerated.json()["approved_revision_number"] is None


def test_approval_is_blocked_when_current_revision_has_hard_errors(review_client) -> None:
    client, _ = review_client
    app.dependency_overrides[get_generation_service] = lambda: GenerationService(
        UnsafeReviewLLM()
    )
    content_id, revision_id = _generate_email(client)

    response = client.post(
        f"/api/v1/content/{content_id}/approve",
        json={"expected_revision_id": revision_id},
    )

    assert response.status_code == 422
    current = client.get(f"/api/v1/content/{content_id}").json()
    assert current["status"] == "draft"
    assert current["approved_revision_number"] is None


@pytest.mark.parametrize("formula", ["=SUM(A1)", "+1+1", "-1+1", "@SUM(A1)", "\t=1", "\r=1"])
def test_csv_export_neutralizes_formula_cells(review_client, formula: str) -> None:
    client, sessions = review_client
    item = ContentItem(
        topic_id="T01",
        channel="email",
        status="draft",
        current_revision_number=1,
    )
    item.revisions.append(
        ContentRevision(
            revision_number=1,
            body=formula,
            subject="Test subject",
            source="human",
            created_by="admin@example.test",
        )
    )
    with sessions() as session:
        session.add(item)
        session.commit()

    response = client.get("/exports/content.csv")

    assert response.status_code == 200
    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert rows[-1]["body"] == f"'{formula}"
