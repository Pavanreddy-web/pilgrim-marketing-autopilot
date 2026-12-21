from datetime import datetime, timezone
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

Channel = Literal["telegram", "email", "instagram", "linkedin"]


class TopicCreate(BaseModel):
    title: str = Field(min_length=1, max_length=500)
    pillar_id: str = Field(min_length=1, max_length=80)

    @field_validator("title", "pillar_id")
    @classmethod
    def strip_required_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value


class PillarSummary(BaseModel):
    id: str
    name: str


class TopicRead(BaseModel):
    id: str
    title: str
    source: str
    created_at: datetime
    pillar: PillarSummary


class GenerationCreate(BaseModel):
    topic_id: str = Field(min_length=1, max_length=40)
    channels: list[Channel] = Field(min_length=1, max_length=4)

    @field_validator("channels")
    @classmethod
    def channels_must_be_unique(cls, value: list[Channel]) -> list[Channel]:
        if len(set(value)) != len(value):
            raise ValueError("target channels must be unique")
        return value


class ValidationFinding(BaseModel):
    code: str
    severity: Literal["error", "warning", "info"]
    message: str


class DraftResult(BaseModel):
    content_id: UUID
    topic_id: str
    channel: Channel
    revision: int
    body: str
    subject: str | None
    product_skus: list[str]
    validation_findings: list[ValidationFinding]


class ChannelFailure(BaseModel):
    channel: Channel
    error_code: str
    message: str


class GenerationResponse(BaseModel):
    status: Literal["succeeded", "partial", "failed", "processing"]
    results: list[DraftResult]
    failures: list[ChannelFailure]
    cached: bool = False


class ContentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    topic_id: str | None
    channel: Channel
    status: str
    current_revision_number: int
    current_revision_id: UUID
    approved_revision_number: int | None
    scheduled_at: datetime | None
    created_at: datetime
    body: str
    subject: str | None
    product_skus: list[str]
    validation_findings: list[ValidationFinding]


class ContentEdit(BaseModel):
    expected_revision_id: UUID
    body: str = Field(min_length=1, max_length=20_000)
    subject: str | None = Field(default=None, max_length=200)

    @field_validator("body")
    @classmethod
    def strip_body(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("body must not be blank")
        return value

    @field_validator("subject")
    @classmethod
    def strip_subject(cls, value: str | None) -> str | None:
        value = value.strip() if value is not None else None
        return value or None


class RevisionAction(BaseModel):
    expected_revision_id: UUID


class ScheduleRequest(BaseModel):
    expected_revision_id: UUID
    scheduled_at: datetime

    @field_validator("scheduled_at")
    @classmethod
    def require_timezone_and_normalize(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("scheduled_at must include a timezone.")
        return value.astimezone(timezone.utc)


class RetryRequest(BaseModel):
    expected_revision_id: UUID
    confirm_ambiguous: bool = False


class PublishAttemptRead(BaseModel):
    id: UUID
    content_revision_id: UUID
    revision_number: int
    idempotency_key: str
    attempt_number: int
    status: str
    provider_status_code: int | None
    error_code: str | None
    provider_post_id: str | None
    retry_at: datetime | None
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime


class AnalyticsRead(BaseModel):
    content_item_id: UUID
    channel: Channel
    source: str
    captured_at: datetime
    metrics: dict[str, int | str]
