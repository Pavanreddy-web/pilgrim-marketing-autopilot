from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
from pydantic import SecretStr

from app.api.dependencies import get_db_session
from app.core.auth import ADMIN_COOKIE
from app.core.config import Settings, get_settings
from app.db.base import Base
from app.main import app
from scripts.seed import seed_database


@pytest.fixture
def auth_client() -> Generator[TestClient, None, None]:
    test_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(test_engine)
    test_session = sessionmaker(bind=test_engine, expire_on_commit=False)
    seed_database(test_engine)
    settings = Settings(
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
    app.dependency_overrides[get_settings] = lambda: settings
    with TestClient(app, base_url="https://testserver") as client:
        yield client
    app.dependency_overrides.clear()
    test_engine.dispose()


def test_admin_routes_require_login_then_allow_authenticated_access(
    auth_client: TestClient,
) -> None:
    client = auth_client
    assert client.get("/health").status_code == 200
    assert client.get("/api/v1/topics").status_code == 401
    assert client.get("/api/v1/content").status_code == 401
    assert client.post(
        "/api/v1/content/generations",
        json={"topic_id": "T01", "channels": ["email"]},
    ).status_code == 401

    login = client.post(
        "/api/v1/auth/login",
        json={"email": "admin@example.test", "password": "test-admin-password"},
    )

    assert login.status_code == 200
    cookie_header = login.headers["set-cookie"].lower()
    assert f"{ADMIN_COOKIE}=" in cookie_header
    assert "httponly" in cookie_header
    assert "secure" in cookie_header
    assert "samesite=lax" in cookie_header
    assert client.get("/api/v1/auth/me").json() == {
        "authenticated": True,
        "email": "admin@example.test",
    }
    assert len(client.get("/api/v1/topics").json()) == 30
    assert client.get("/api/v1/content").json() == []

    assert client.post("/api/v1/auth/logout").status_code == 200
    assert client.get("/api/v1/auth/me").status_code == 401


def test_invalid_credentials_do_not_issue_a_session(auth_client: TestClient) -> None:
    response = auth_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@example.test", "password": "wrong-password"},
    )

    assert response.status_code == 401
    assert ADMIN_COOKIE not in auth_client.cookies


def test_tampered_session_cookie_is_rejected(auth_client: TestClient) -> None:
    auth_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@example.test", "password": "test-admin-password"},
    )
    token = auth_client.cookies.get(ADMIN_COOKIE)
    assert token is not None
    auth_client.cookies.set(ADMIN_COOKIE, token + "tampered", domain="testserver.local", path="/")

    assert auth_client.get("/api/v1/auth/me").status_code == 401
