from datetime import datetime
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
    severity: Literal["error", "warning"]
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
    created_at: datetime
    body: str
    subject: str | None
    product_skus: list[str]
    validation_findings: list[ValidationFinding]
