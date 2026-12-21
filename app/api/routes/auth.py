import hmac
import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field, SecretStr, field_validator

from app.core.auth import (
    ADMIN_COOKIE,
    SESSION_MAX_AGE_SECONDS,
    create_session_token,
    require_admin,
    session_cookie_is_secure,
)
from app.core.config import Settings, get_settings

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: SecretStr = Field(min_length=1, max_length=256)

    @field_validator("email")
    @classmethod
    def strip_email(cls, value: str) -> str:
        return value.strip()


class LoginResponse(BaseModel):
    authenticated: bool
    email: str


class LogoutResponse(BaseModel):
    logged_out: bool


@router.post("/login", response_model=LoginResponse)
def login(
    payload: LoginRequest,
    response: Response,
    settings: Annotated[Settings, Depends(get_settings)],
) -> LoginResponse:
    admin_email = settings.admin_email.strip()
    admin_password = settings.admin_password.get_secret_value()
    session_secret = settings.session_secret.get_secret_value()
    if not admin_email or not admin_password or len(session_secret) < 32:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Admin authentication is not configured.",
        )

    email_matches = hmac.compare_digest(
        payload.email.encode("utf-8"), admin_email.encode("utf-8")
    )
    password_matches = hmac.compare_digest(
        payload.password.get_secret_value().encode("utf-8"),
        admin_password.encode("utf-8"),
    )
    if not (email_matches and password_matches):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )

    response.set_cookie(
        key=ADMIN_COOKIE,
        value=create_session_token(
            admin_email, session_secret, int(time.time()) + SESSION_MAX_AGE_SECONDS
        ),
        max_age=SESSION_MAX_AGE_SECONDS,
        path="/",
        secure=session_cookie_is_secure(settings),
        httponly=True,
        samesite="lax",
    )
    return LoginResponse(authenticated=True, email=admin_email)


@router.post("/logout", response_model=LogoutResponse)
def logout(
    response: Response,
    settings: Annotated[Settings, Depends(get_settings)],
) -> LogoutResponse:
    response.delete_cookie(
        key=ADMIN_COOKIE,
        path="/",
        secure=session_cookie_is_secure(settings),
        httponly=True,
        samesite="lax",
    )
    return LogoutResponse(logged_out=True)


@router.get("/me", response_model=LoginResponse)
def who_am_i(
    email: Annotated[str, Depends(require_admin)],
) -> LoginResponse:
    return LoginResponse(authenticated=True, email=email)
