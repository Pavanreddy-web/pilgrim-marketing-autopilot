from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.dependencies import get_db_session
from app.api.schemas import AnalyticsRead
from app.core.auth import require_admin
from app.db.models import ContentItem, PerformanceMetric

router = APIRouter(
    prefix="/api/v1",
    tags=["analytics"],
    dependencies=[Depends(require_admin)],
)


@router.get("/analytics", response_model=list[AnalyticsRead])
def list_analytics(session: Session = Depends(get_db_session)) -> list[dict[str, object]]:
    rows = session.execute(
        select(
            PerformanceMetric.content_item_id,
            ContentItem.channel,
            PerformanceMetric.source,
            PerformanceMetric.captured_at,
            PerformanceMetric.metrics,
        )
        .join(ContentItem, ContentItem.id == PerformanceMetric.content_item_id)
        .order_by(PerformanceMetric.captured_at.desc())
    ).all()
    return [
        {
            "content_item_id": row.content_item_id,
            "channel": row.channel,
            "source": row.source,
            "captured_at": row.captured_at,
            "metrics": row.metrics,
        }
        for row in rows
    ]
