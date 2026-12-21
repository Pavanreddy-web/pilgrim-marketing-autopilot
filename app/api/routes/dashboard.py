import csv
import io
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.api.dependencies import get_db_session
from app.api.schemas import Channel
from app.core.auth import (
    ADMIN_COOKIE,
    require_admin,
    session_cookie_is_secure,
)
from app.core.config import Settings, get_settings
from app.db.models import ContentItem, Product, PublishAttempt, Topic

router = APIRouter(tags=["dashboard"])
templates = Jinja2Templates(
    directory=str(Path(__file__).resolve().parents[2] / "templates")
)
ContentStatus = Literal[
    "draft", "approved", "scheduled", "publishing", "published", "failed", "cancelled"
]
CHANNELS = ("telegram", "email", "instagram", "linkedin")
STATUSES = (
    "draft",
    "approved",
    "scheduled",
    "publishing",
    "published",
    "failed",
    "cancelled",
)
CONTENT_LIMIT = 100


def _browser_admin(
    request: Request,
    settings: Settings,
) -> str | None:
    try:
        return require_admin(request, settings)
    except HTTPException as exc:
        if exc.status_code == 401:
            return None
        raise


def _content_rows(
    session: Session,
    channel: Channel | None,
    status: ContentStatus | None,
    topic_id: str | None,
) -> list[ContentItem]:
    query = (
        select(ContentItem)
        .options(selectinload(ContentItem.revisions))
        .order_by(ContentItem.created_at.desc(), ContentItem.id)
    )
    if channel:
        query = query.where(ContentItem.channel == channel)
    if status:
        query = query.where(ContentItem.status == status)
    if topic_id:
        query = query.where(ContentItem.topic_id == topic_id)
    return list(session.scalars(query.limit(CONTENT_LIMIT)))


def _dashboard_context(
    request: Request,
    session: Session,
    email: str,
    channel: Channel | None,
    status: ContentStatus | None,
    topic_id: str | None,
) -> dict[str, object]:
    status_counts = dict(
        session.execute(
            select(ContentItem.status, func.count()).group_by(ContentItem.status)
        ).all()
    )
    kpis = {
        "topics": session.scalar(select(func.count()).select_from(Topic)) or 0,
        "drafts": status_counts.get("draft", 0),
        "approved": status_counts.get("approved", 0),
        "scheduled": status_counts.get("scheduled", 0),
        "published": status_counts.get("published", 0),
        "failed": status_counts.get("failed", 0),
    }
    return {
        "request": request,
        "email": email,
        "kpis": kpis,
        "items": _content_rows(session, channel, status, topic_id),
        "topics": list(
            session.scalars(select(Topic).order_by(Topic.created_at, Topic.id))
        ),
        "channels": CHANNELS,
        "statuses": STATUSES,
        "selected_channel": channel or "",
        "selected_status": status or "",
        "selected_topic_id": topic_id or "",
        "content_limit": CONTENT_LIMIT,
    }


@router.get("/login")
def login_page(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> Response:
    if _browser_admin(request, settings):
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={"request": request},
    )


@router.get("/")
def dashboard(
    request: Request,
    channel: Channel | None = None,
    status: ContentStatus | None = None,
    topic_id: str | None = None,
    settings: Settings = Depends(get_settings),
    session: Session = Depends(get_db_session),
) -> Response:
    email = _browser_admin(request, settings)
    if email is None:
        return RedirectResponse("/login", status_code=303)
    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context=_dashboard_context(request, session, email, channel, status, topic_id),
    )


@router.get("/partials/content-table")
def content_table_partial(
    request: Request,
    channel: Channel | None = None,
    status: ContentStatus | None = None,
    topic_id: str | None = None,
    settings: Settings = Depends(get_settings),
    session: Session = Depends(get_db_session),
) -> Response:
    email = _browser_admin(request, settings)
    if email is None:
        return RedirectResponse("/login", status_code=303)
    return templates.TemplateResponse(
        request=request,
        name="content_table.html",
        context={
            "request": request,
            "items": _content_rows(session, channel, status, topic_id),
            "content_limit": CONTENT_LIMIT,
        },
    )


@router.get("/content/{content_id}")
def content_review_page(
    content_id: UUID,
    request: Request,
    settings: Settings = Depends(get_settings),
    session: Session = Depends(get_db_session),
) -> Response:
    email = _browser_admin(request, settings)
    if email is None:
        return RedirectResponse("/login", status_code=303)
    item = session.scalar(
        select(ContentItem)
        .options(selectinload(ContentItem.revisions))
        .where(ContentItem.id == content_id)
    )
    if item is None:
        raise HTTPException(status_code=404, detail="Content item not found.")
    current = next(
        revision
        for revision in item.revisions
        if revision.revision_number == item.current_revision_number
    )
    topic = (
        session.scalar(
            select(Topic)
            .options(selectinload(Topic.pillar))
            .where(Topic.id == item.topic_id)
        )
        if item.topic_id
        else None
    )
    products = (
        list(
            session.scalars(
                select(Product).where(Product.sku.in_(current.product_skus))
            )
        )
        if current.product_skus
        else []
    )
    attempts = list(
        session.scalars(
            select(PublishAttempt)
            .where(PublishAttempt.content_item_id == item.id)
            .order_by(PublishAttempt.attempt_number.desc())
        )
    )
    has_errors = any(
        finding.get("severity") == "error"
        for finding in current.validation_findings
    )
    return templates.TemplateResponse(
        request=request,
        name="content_detail.html",
        context={
            "request": request,
            "email": email,
            "item": item,
            "current": current,
            "topic": topic,
            "products": products,
            "attempts": attempts,
            "latest_attempt": attempts[0] if attempts else None,
            "can_publish": item.channel in {"telegram", "email"},
            "can_edit": item.status in {"draft", "approved", "scheduled", "failed"},
            "history": sorted(
                item.revisions, key=lambda revision: revision.revision_number, reverse=True
            ),
            "has_errors": has_errors,
        },
    )


@router.post("/logout")
def browser_logout(settings: Settings = Depends(get_settings)) -> Response:
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(
        key=ADMIN_COOKIE,
        path="/",
        secure=session_cookie_is_secure(settings),
        httponly=True,
        samesite="lax",
    )
    return response


def _csv_safe(value: object | None) -> str:
    text = "" if value is None else str(value)
    return f"'{text}" if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


@router.get("/exports/content.csv")
def export_content_csv(
    request: Request,
    settings: Settings = Depends(get_settings),
    session: Session = Depends(get_db_session),
) -> Response:
    if _browser_admin(request, settings) is None:
        return RedirectResponse("/login", status_code=303)
    items = list(
        session.scalars(
            select(ContentItem)
            .options(selectinload(ContentItem.revisions))
            .order_by(ContentItem.created_at, ContentItem.id)
        )
    )
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(
        ["content_id", "topic_id", "channel", "status", "revision", "subject", "body", "product_skus"]
    )
    for item in items:
        revision = next(
            row
            for row in item.revisions
            if row.revision_number == item.current_revision_number
        )
        writer.writerow(
            [
                _csv_safe(item.id),
                _csv_safe(item.topic_id),
                _csv_safe(item.channel),
                _csv_safe(item.status),
                _csv_safe(item.current_revision_number),
                _csv_safe(revision.subject),
                _csv_safe(revision.body),
                _csv_safe(", ".join(revision.product_skus)),
            ]
        )
    return Response(
        output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="pilgrim-content.csv"'},
    )
