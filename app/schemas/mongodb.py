"""Pydantic schemas for MongoDB documents."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.constants import (
    APP_TIMEZONE,
    ConversationStatus,
    Language,
    TimeSlot,
    UrgencyLevel,
)


def _ist_now() -> datetime:
    return datetime.now(APP_TIMEZONE)


class TranscriptMessage(BaseModel):
    """Single turn in a simulated text conversation."""

    role: str = Field(..., pattern="^(agent|customer|system)$")
    content: str = Field(..., min_length=1)
    timestamp: datetime = Field(default_factory=_ist_now)


class ConversationTimestamps(BaseModel):
    """Lifecycle timestamps for a conversation."""

    started_at: datetime = Field(default_factory=_ist_now)
    updated_at: datetime = Field(default_factory=_ist_now)
    ended_at: datetime | None = None


class CallTranscriptDocument(BaseModel):
    """Document schema for the call_transcripts collection."""

    conversation_id: str = Field(..., min_length=1)
    visit_id: str = Field(..., min_length=1)
    customer_id: str = Field(..., min_length=1)
    language: Language = Language.ENGLISH
    messages: list[TranscriptMessage] = Field(default_factory=list)
    timestamps: ConversationTimestamps = Field(default_factory=ConversationTimestamps)
    conversation_status: ConversationStatus = ConversationStatus.IN_PROGRESS

    def to_mongo(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


class ExtractedDetailsDocument(BaseModel):
    """Document schema for the extracted_details collection."""

    visit_id: str = Field(..., min_length=1)
    appliance: str = Field(..., min_length=1)
    problem_description: str = Field(..., min_length=1)
    landmark: str | None = None
    preferred_time_slot: TimeSlot | None = None
    urgency: UrgencyLevel = UrgencyLevel.MEDIUM
    missing_fields: list[str] = Field(default_factory=list)
    extraction_timestamp: datetime = Field(default_factory=_ist_now)

    def to_mongo(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


class AgentDecisionLogDocument(BaseModel):
    """Document schema for the agent_decision_logs collection."""

    visit_id: str = Field(..., min_length=1)
    agent_name: str = Field(..., min_length=1)
    action: str = Field(..., min_length=1)
    decision_reason: str = Field(..., min_length=1)
    human_handoff_required: bool = False
    error_details: str | None = None
    timestamp: datetime = Field(default_factory=_ist_now)

    def to_mongo(self) -> dict[str, Any]:
        return self.model_dump(mode="json")
