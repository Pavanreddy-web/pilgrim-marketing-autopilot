from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.api.dependencies import get_db_session, get_generation_service
from app.api.schemas import (
    ContentEdit,
    ContentRead,
    GenerationCreate,
    GenerationResponse,
    PublishAttemptRead,
    RevisionAction,
    RetryRequest,
    ScheduleRequest,
)
from app.core.auth import require_admin
from app.db.models import ContentItem, PublishAttempt
from app.providers.llm import DraftOutput, LLMError
from app.services.generation import (
    GenerationInProgress,
    GenerationService,
    IdempotencyConflict,
    TopicNotFound,
)
from app.services.revisions import (
    ApprovalBlocked,
    ContentNotEditable,
    ContentNotFound,
    RevisionConflict,
    approve_revision,
    save_revision,
)
from app.services.publishing import (
    AmbiguousPublishConfirmationRequired,
    PublishConflict,
    PublishContentNotFound,
    RevisionNotApproved,
    UnsupportedPublishChannel,
    cancel_scheduled,
    publish_now,
    retry_content,
    schedule_content,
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
        current_revision_id=revision.id,
        approved_revision_number=item.approved_revision_number,
        scheduled_at=item.scheduled_at,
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


@router.patch("/content/{content_id}", response_model=ContentRead)
def edit_content(
    content_id: UUID,
    payload: ContentEdit,
    email: str = Depends(require_admin),
    session: Session = Depends(get_db_session),
) -> ContentRead:
    try:
        revised = save_revision(
            session,
            content_id,
            payload.expected_revision_id,
            DraftOutput(body=payload.body, subject=payload.subject),
            source="human",
            created_by=email,
        )
    except RevisionConflict as exc:
        raise HTTPException(
            status_code=409, detail="The content changed; reload before editing."
        ) from exc
    except ContentNotEditable as exc:
        raise HTTPException(
            status_code=409, detail="This content can no longer be edited."
        ) from exc
    except ContentNotFound as exc:
        raise HTTPException(status_code=404, detail="Content item not found.") from exc
    return _content_read(revised)


@router.post("/content/{content_id}/approve", response_model=ContentRead)
def approve_content(
    content_id: UUID,
    payload: RevisionAction,
    email: str = Depends(require_admin),
    session: Session = Depends(get_db_session),
) -> ContentRead:
    try:
        item = approve_revision(
            session, content_id, payload.expected_revision_id, approved_by=email
        )
    except ContentNotFound as exc:
        raise HTTPException(status_code=404, detail="Content item not found.") from exc
    except RevisionConflict as exc:
        raise HTTPException(
            status_code=409, detail="Only the current revision can be approved."
        ) from exc
    except ContentNotEditable as exc:
        raise HTTPException(
            status_code=409, detail="This content cannot be approved in its current state."
        ) from exc
    except ApprovalBlocked as exc:
        raise HTTPException(
            status_code=422,
            detail="Resolve all hard validation errors before approving this revision.",
        ) from exc
    return _content_read(item)


@router.post("/content/{content_id}/regenerate", response_model=ContentRead)
def regenerate_content(
    content_id: UUID,
    payload: RevisionAction,
    service: GenerationService = Depends(get_generation_service),
    email: str = Depends(require_admin),
    session: Session = Depends(get_db_session),
) -> ContentRead:
    item = session.scalar(
        select(ContentItem)
        .options(selectinload(ContentItem.revisions))
        .where(ContentItem.id == content_id)
    )
    if item is None:
        raise HTTPException(status_code=404, detail="Content item not found.")
    try:
        revised = service.regenerate_revision(
            session, item, payload.expected_revision_id, requested_by=email
        )
    except RevisionConflict as exc:
        raise HTTPException(
            status_code=409, detail="The content changed; reload before regenerating."
        ) from exc
    except ContentNotEditable as exc:
        raise HTTPException(
            status_code=409, detail="This content cannot be regenerated in its current state."
        ) from exc
    except LLMError as exc:
        raise HTTPException(
            status_code=502, detail=f"Draft regeneration failed ({exc.code})."
        ) from exc
    except ContentNotFound as exc:
        raise HTTPException(status_code=404, detail="Content item not found.") from exc
    return _content_read(revised)


@router.post("/content/{content_id}/schedule", response_model=ContentRead)
def schedule_content_item(
    content_id: UUID,
    payload: ScheduleRequest,
    response: Response,
    session: Session = Depends(get_db_session),
) -> ContentRead:
    try:
        item, created = schedule_content(
            session,
            content_id,
            payload.expected_revision_id,
            payload.scheduled_at,
        )
    except PublishContentNotFound as exc:
        raise HTTPException(status_code=404, detail="Content item not found.") from exc
    except (PublishConflict, RevisionNotApproved) as exc:
        raise HTTPException(
            status_code=409, detail="Only the approved current revision can be scheduled."
        ) from exc
    except UnsupportedPublishChannel as exc:
        raise HTTPException(
            status_code=422,
            detail="Publishing is currently available only for Telegram and email.",
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return _content_read(item)


@router.post("/content/{content_id}/publish", response_model=ContentRead)
def publish_content_now(
    content_id: UUID,
    payload: RevisionAction,
    response: Response,
    session: Session = Depends(get_db_session),
) -> ContentRead:
    try:
        item, queued = publish_now(
            session, content_id, payload.expected_revision_id
        )
    except PublishContentNotFound as exc:
        raise HTTPException(status_code=404, detail="Content item not found.") from exc
    except (PublishConflict, RevisionNotApproved) as exc:
        raise HTTPException(
            status_code=409, detail="Only the approved current revision can be published."
        ) from exc
    except UnsupportedPublishChannel as exc:
        raise HTTPException(
            status_code=422,
            detail="Publishing is currently available only for Telegram and email.",
        ) from exc
    response.status_code = status.HTTP_202_ACCEPTED if queued else status.HTTP_200_OK
    return _content_read(item)


@router.post("/content/{content_id}/retry", response_model=ContentRead)
def retry_content_item(
    content_id: UUID,
    payload: RetryRequest,
    response: Response,
    session: Session = Depends(get_db_session),
) -> ContentRead:
    try:
        item, queued = retry_content(
            session,
            content_id,
            payload.expected_revision_id,
            confirm_ambiguous=payload.confirm_ambiguous,
        )
    except PublishContentNotFound as exc:
        raise HTTPException(status_code=404, detail="Content item not found.") from exc
    except AmbiguousPublishConfirmationRequired as exc:
        raise HTTPException(
            status_code=409,
            detail="The provider may have accepted this publish. Reconcile it before explicitly confirming a retry.",
        ) from exc
    except (PublishConflict, RevisionNotApproved) as exc:
        raise HTTPException(
            status_code=409, detail="Only a failed item with its approved revision can be retried."
        ) from exc
    except UnsupportedPublishChannel as exc:
        raise HTTPException(
            status_code=422,
            detail="Publishing is currently available only for Telegram and email.",
        ) from exc
    response.status_code = status.HTTP_202_ACCEPTED if queued else status.HTTP_200_OK
    return _content_read(item)


@router.post("/content/{content_id}/cancel", response_model=ContentRead)
def cancel_content_schedule(
    content_id: UUID,
    payload: RevisionAction,
    response: Response,
    session: Session = Depends(get_db_session),
) -> ContentRead:
    try:
        item, _cancelled = cancel_scheduled(
            session, content_id, payload.expected_revision_id
        )
    except PublishContentNotFound as exc:
        raise HTTPException(status_code=404, detail="Content item not found.") from exc
    except (PublishConflict, RevisionNotApproved) as exc:
        raise HTTPException(
            status_code=409, detail="Only a scheduled item with its approved revision can be cancelled."
        ) from exc
    except UnsupportedPublishChannel as exc:
        raise HTTPException(
            status_code=422,
            detail="Publishing is currently available only for Telegram and email.",
        ) from exc
    response.status_code = status.HTTP_200_OK
    return _content_read(item)


@router.get(
    "/content/{content_id}/attempts",
    response_model=list[PublishAttemptRead],
)
def list_publish_attempts(
    content_id: UUID,
    session: Session = Depends(get_db_session),
) -> list[PublishAttempt]:
    if session.get(ContentItem, content_id) is None:
        raise HTTPException(status_code=404, detail="Content item not found.")
    return list(
        session.scalars(
            select(PublishAttempt)
            .where(PublishAttempt.content_item_id == content_id)
            .order_by(PublishAttempt.attempt_number.desc(), PublishAttempt.created_at.desc())
        )
    )
