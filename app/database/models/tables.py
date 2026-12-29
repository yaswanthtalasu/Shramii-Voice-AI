"""PostgreSQL ORM table definitions for appointment and schedule management."""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.constants import (
    APP_TIMEZONE,
    CallResponseStatus,
    Language,
    TechnicianAvailability,
    VALID_TIME_SLOTS,
    VisitStatus,
    WaitingListPriority,
    WaitingListStatus,
)
from app.database.postgres import Base


def ist_now() -> datetime:
    """Return current timezone-aware datetime in Asia/Kolkata."""
    return datetime.now(APP_TIMEZONE)


def _sql_in_list(values: tuple[str, ...] | list[str]) -> str:
    return ", ".join(f"'{v}'" for v in values)


_TIME_SLOT_VALUES = _sql_in_list(VALID_TIME_SLOTS)
_VISIT_STATUS_VALUES = _sql_in_list([s.value for s in VisitStatus])
_LANGUAGE_VALUES = _sql_in_list([l.value for l in Language])
_TECH_AVAIL_VALUES = _sql_in_list([a.value for a in TechnicianAvailability])
_WAIT_STATUS_VALUES = _sql_in_list([w.value for w in WaitingListStatus])
_WAIT_PRIORITY_VALUES = _sql_in_list([p.value for p in WaitingListPriority])
_CALL_RESP_VALUES = _sql_in_list([c.value for c in CallResponseStatus])


class Customer(Base):
    """Customer master record."""

    __tablename__ = "customers"
    __table_args__ = (
        CheckConstraint(
            f"preferred_language IN ({_LANGUAGE_VALUES})",
            name="ck_customers_preferred_language",
        ),
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    phone_number: Mapped[str] = mapped_column(
        String(20), nullable=False, unique=True, index=True
    )
    preferred_language: Mapped[str] = mapped_column(
        String(10), nullable=False, default=Language.ENGLISH.value
    )
    address: Mapped[str] = mapped_column(Text, nullable=False)
    do_not_call: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=ist_now
    )

    visits: Mapped[list[Visit]] = relationship(
        back_populates="customer", cascade="all, delete-orphan"
    )
    waiting_entries: Mapped[list[WaitingListEntry]] = relationship(
        back_populates="customer", cascade="all, delete-orphan"
    )


class Technician(Base):
    """Field-service technician with appliance specializations."""

    __tablename__ = "technicians"
    __table_args__ = (
        CheckConstraint(
            f"availability_status IN ({_TECH_AVAIL_VALUES})",
            name="ck_technicians_availability_status",
        ),
    )

    technician_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)
    specialization: Mapped[list[str]] = mapped_column(
        ARRAY(String(60)), nullable=False
    )
    availability_status: Mapped[str] = mapped_column(
        String(30), nullable=False, default=TechnicianAvailability.AVAILABLE.value
    )

    schedule_allocations: Mapped[list[FinalSchedule]] = relationship(
        back_populates="technician"
    )


class Visit(Base):
    """Booked customer repair visit."""

    __tablename__ = "visits"
    __table_args__ = (
        CheckConstraint(
            f"status IN ({_VISIT_STATUS_VALUES})",
            name="ck_visits_status",
        ),
        CheckConstraint(
            f"original_time_slot IN ({_TIME_SLOT_VALUES})",
            name="ck_visits_original_time_slot",
        ),
        Index("ix_visits_scheduled_date_status", "scheduled_date", "status"),
    )

    visit_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("customers.customer_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    appliance_type: Mapped[str] = mapped_column(String(60), nullable=False)
    scheduled_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    status: Mapped[str] = mapped_column(
        String(40), nullable=False, default=VisitStatus.PENDING_CONFIRMATION.value
    )
    original_time_slot: Mapped[str] = mapped_column(String(20), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=ist_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=ist_now, onupdate=ist_now
    )

    customer: Mapped[Customer] = relationship(back_populates="visits")
    call_responses: Mapped[list[CallResponse]] = relationship(
        back_populates="visit", cascade="all, delete-orphan"
    )
    final_schedule: Mapped[FinalSchedule | None] = relationship(
        back_populates="visit", uselist=False, cascade="all, delete-orphan"
    )


class WaitingListEntry(Base):
    """Customer waiting-list request eligible for open slots."""

    __tablename__ = "waiting_list"
    __table_args__ = (
        CheckConstraint(
            f"preferred_time_slot IN ({_TIME_SLOT_VALUES})",
            name="ck_waiting_list_preferred_time_slot",
        ),
        CheckConstraint(
            f"priority IN ({_WAIT_PRIORITY_VALUES})",
            name="ck_waiting_list_priority",
        ),
        CheckConstraint(
            f"status IN ({_WAIT_STATUS_VALUES})",
            name="ck_waiting_list_status",
        ),
        Index(
            "ix_waiting_list_date_slot_status",
            "preferred_date",
            "preferred_time_slot",
            "status",
        ),
    )

    waiting_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("customers.customer_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    appliance_type: Mapped[str] = mapped_column(String(60), nullable=False)
    preferred_date: Mapped[date] = mapped_column(Date, nullable=False)
    preferred_time_slot: Mapped[str] = mapped_column(String(20), nullable=False)
    priority: Mapped[str] = mapped_column(
        String(20), nullable=False, default=WaitingListPriority.MEDIUM.value
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=WaitingListStatus.WAITING.value
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=ist_now
    )

    customer: Mapped[Customer] = relationship(back_populates="waiting_entries")


class CallResponse(Base):
    """Audit log of customer call attempt outcomes."""

    __tablename__ = "call_responses"
    __table_args__ = (
        CheckConstraint(
            f"response_status IN ({_CALL_RESP_VALUES})",
            name="ck_call_responses_status",
        ),
        CheckConstraint("attempt_number >= 1", name="ck_call_responses_attempt_min"),
        UniqueConstraint(
            "visit_id",
            "attempt_number",
            name="uq_call_responses_visit_attempt",
        ),
    )

    response_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    visit_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("visits.visit_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    response: Mapped[str] = mapped_column(Text, nullable=False)
    response_status: Mapped[str] = mapped_column(String(40), nullable=False)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=ist_now
    )

    visit: Mapped[Visit] = relationship(back_populates="call_responses")


class FinalSchedule(Base):
    """Authoritative technician-slot allocation table.

    Enforces:
    1. No technician double-booking via UNIQUE(technician_id, scheduled_date, time_slot).
    2. At most one active allocation per visit via DEFERRABLE UNIQUE(visit_id),
       allowing a transaction to reserve a new slot before releasing the old one.
    """

    __tablename__ = "final_schedule"
    __table_args__ = (
        CheckConstraint(
            f"time_slot IN ({_TIME_SLOT_VALUES})",
            name="ck_final_schedule_time_slot",
        ),
        UniqueConstraint(
            "technician_id",
            "scheduled_date",
            "time_slot",
            name="uq_final_schedule_tech_date_slot",
        ),
        UniqueConstraint(
            "visit_id",
            name="uq_final_schedule_visit_id",
            deferrable=True,
            initially="DEFERRED",
        ),
        Index("ix_final_schedule_date_slot", "scheduled_date", "time_slot"),
    )

    schedule_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    visit_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("visits.visit_id", ondelete="CASCADE"),
        nullable=False,
    )
    technician_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("technicians.technician_id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    scheduled_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    time_slot: Mapped[str] = mapped_column(String(20), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=ist_now
    )

    visit: Mapped[Visit] = relationship(back_populates="final_schedule")
    technician: Mapped[Technician] = relationship(back_populates="schedule_allocations")
