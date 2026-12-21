from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.api.dependencies import get_db_session, get_generation_service
from app.api.schemas import (
    ContentRead,
    GenerationCreate,
    GenerationResponse,
)
from app.core.auth import require_admin
from app.db.models import ContentItem
from app.services.generation import (
    GenerationInProgress,
    GenerationService,
    IdempotencyConflict,
    TopicNotFound,
)

router = APIRouter(
    prefix="/api/v1",
    tags=["content"],
    dependencies=[Depends(require_admin)],
)


def _content_read(item: ContentItem) -> ContentRead:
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
    return ContentRead(
        id=item.id,
        topic_id=item.topic_id,
        channel=item.channel,
        status=item.status,
        current_revision_number=item.current_revision_number,
        created_at=item.created_at,
        body=revision.body,
        subject=revision.subject,
        product_skus=revision.product_skus,
        validation_findings=revision.validation_findings,
    )


@router.post(
    "/content/generations",
    response_model=GenerationResponse,
    responses={207: {"model": GenerationResponse}, 502: {"model": GenerationResponse}},
)
def generate_content(
    payload: GenerationCreate,
    response: Response,
    idempotency_key: str | None = Header(
        default=None, alias="Idempotency-Key", max_length=255
    ),
    session: Session = Depends(get_db_session),
    service: GenerationService = Depends(get_generation_service),
) -> GenerationResponse:
    if idempotency_key is not None and not idempotency_key.strip():
        raise HTTPException(status_code=400, detail="Idempotency-Key must not be blank.")
    try:
        result = service.generate(
            session,
            payload.topic_id,
            list(payload.channels),
            idempotency_key.strip() if idempotency_key else None,
        )
    except TopicNotFound as exc:
        raise HTTPException(status_code=404, detail="Topic not found.") from exc
    except IdempotencyConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except GenerationInProgress as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    output = GenerationResponse.model_validate(result)
    if output.cached:
        response.status_code = status.HTTP_200_OK
    elif output.status == "partial":
        response.status_code = status.HTTP_207_MULTI_STATUS
    elif output.status == "failed":
        response.status_code = status.HTTP_502_BAD_GATEWAY
    else:
        response.status_code = status.HTTP_201_CREATED
    return output


@router.get("/content", response_model=list[ContentRead])
def list_content(
    limit: int = Query(default=50, ge=1, le=100),
    session: Session = Depends(get_db_session),
) -> list[ContentRead]:
    items = session.scalars(
        select(ContentItem)
        .options(selectinload(ContentItem.revisions))
        .order_by(ContentItem.created_at.desc(), ContentItem.id)
        .limit(limit)
    ).all()
    return [_content_read(item) for item in items]


@router.get("/content/{content_id}", response_model=ContentRead)
def get_content(
    content_id: UUID,
    session: Session = Depends(get_db_session),
) -> ContentRead:
    item = session.scalar(
        select(ContentItem)
        .options(selectinload(ContentItem.revisions))
        .where(ContentItem.id == content_id)
    )
    if item is None:
        raise HTTPException(status_code=404, detail="Content item not found.")
    return _content_read(item)
