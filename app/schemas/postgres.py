"""Pydantic schemas for PostgreSQL entities and scheduling operations."""

from __future__ import annotations

import uuid
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field

from app.constants import (
    CallResponseStatus,
    Language,
    TechnicianAvailability,
    TimeSlot,
    VisitStatus,
    WaitingListPriority,
    WaitingListStatus,
)


class CustomerCreate(BaseModel):
    """Input schema for creating or upserting a customer."""

    customer_id: uuid.UUID | None = None
    name: str = Field(..., min_length=1, max_length=120)
    phone_number: str = Field(..., min_length=8, max_length=20)
    preferred_language: Language = Language.ENGLISH
    address: str = Field(..., min_length=3)
    do_not_call: bool = False


class CustomerRead(BaseModel):
    """Output schema for customer records."""

    model_config = ConfigDict(from_attributes=True)

    customer_id: uuid.UUID
    name: str
    phone_number: str
    preferred_language: Language
    address: str
    do_not_call: bool
    created_at: datetime


class TechnicianCreate(BaseModel):
    """Input schema for creating or upserting a technician."""

    technician_id: uuid.UUID | None = None
    name: str = Field(..., min_length=1, max_length=120)
    specialization: list[str] = Field(..., min_length=1)
    availability_status: TechnicianAvailability = TechnicianAvailability.AVAILABLE


class TechnicianRead(BaseModel):
    """Output schema for technician records."""

    model_config = ConfigDict(from_attributes=True)

    technician_id: uuid.UUID
    name: str
    specialization: list[str]
    availability_status: TechnicianAvailability


class VisitCreate(BaseModel):
    """Input schema for creating a visit."""

    visit_id: uuid.UUID | None = None
    customer_id: uuid.UUID
    appliance_type: str = Field(..., min_length=1, max_length=60)
    scheduled_date: date
    status: VisitStatus = VisitStatus.PENDING_CONFIRMATION
    original_time_slot: TimeSlot


class VisitRead(BaseModel):
    """Output schema for visit records."""

    model_config = ConfigDict(from_attributes=True)

    visit_id: uuid.UUID
    customer_id: uuid.UUID
    appliance_type: str
    scheduled_date: date
    status: VisitStatus
    original_time_slot: TimeSlot
    created_at: datetime
    updated_at: datetime


class WaitingListCreate(BaseModel):
    """Input schema for creating a waiting-list entry."""

    waiting_id: uuid.UUID | None = None
    customer_id: uuid.UUID
    appliance_type: str = Field(..., min_length=1, max_length=60)
    preferred_date: date
    preferred_time_slot: TimeSlot
    priority: WaitingListPriority = WaitingListPriority.MEDIUM
    status: WaitingListStatus = WaitingListStatus.WAITING


class CallResponseCreate(BaseModel):
    """Input schema for logging a call response."""

    response_id: uuid.UUID | None = None
    visit_id: uuid.UUID
    response: str = Field(..., min_length=1)
    response_status: CallResponseStatus
    attempt_number: int = Field(default=1, ge=1)


class ScheduleAllocationCreate(BaseModel):
    """Input schema for allocating a technician slot in final_schedule."""

    schedule_id: uuid.UUID | None = None
    visit_id: uuid.UUID
    technician_id: uuid.UUID
    scheduled_date: date
    time_slot: TimeSlot
