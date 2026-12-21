import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.api.dependencies import get_db_session
from app.api.schemas import TopicCreate, TopicRead
from app.core.auth import require_admin
from app.db.models import ContentPillar, Topic

router = APIRouter(
    prefix="/api/v1/topics",
    tags=["topics"],
    dependencies=[Depends(require_admin)],
)


@router.get("", response_model=list[TopicRead])
def list_topics(session: Session = Depends(get_db_session)) -> list[Topic]:
    return list(
        session.scalars(
            select(Topic)
            .options(selectinload(Topic.pillar))
            .order_by(Topic.created_at, Topic.id)
        )
    )


@router.post("", response_model=TopicRead, status_code=status.HTTP_201_CREATED)
def create_topic(
    payload: TopicCreate,
    session: Session = Depends(get_db_session),
) -> Topic:
    pillar = session.get(ContentPillar, payload.pillar_id)
    if pillar is None:
        raise HTTPException(status_code=404, detail="Content pillar not found.")
    topic = Topic(
        id=f"user_{uuid.uuid4().hex}",
        title=payload.title,
        pillar=pillar,
        source="user",
    )
    session.add(topic)
    session.commit()
    session.refresh(topic)
    return topic
