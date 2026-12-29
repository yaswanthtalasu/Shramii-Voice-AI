"""PostgreSQL repository functions with transactional scheduling guarantees."""

from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import and_, delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.constants import TechnicianAvailability, TimeSlot, VisitStatus
from app.database.models.tables import (
    CallResponse,
    Customer,
    FinalSchedule,
    Technician,
    Visit,
    WaitingListEntry,
    ist_now,
)
from app.schemas.postgres import (
    CallResponseCreate,
    CustomerCreate,
    ScheduleAllocationCreate,
    TechnicianCreate,
    VisitCreate,
    WaitingListCreate,
)


class SchedulingConflictError(RuntimeError):
    """Raised when a slot allocation violates technician or visit uniqueness."""


class PostgresRepository:
    """Data-access and transactional scheduling operations for PostgreSQL."""

    def __init__(self, session: Session) -> None:
        self.session = session

    # ------------------------------------------------------------------
    # Customers
    # ------------------------------------------------------------------
    def upsert_customer(self, data: CustomerCreate) -> Customer:
        existing = self.session.scalar(
            select(Customer).where(Customer.phone_number == data.phone_number)
        )
        if existing is not None:
            existing.name = data.name
            existing.preferred_language = data.preferred_language.value
            existing.address = data.address
            existing.do_not_call = data.do_not_call
            self.session.flush()
            return existing

        customer = Customer(
            customer_id=data.customer_id or uuid.uuid4(),
            name=data.name,
            phone_number=data.phone_number,
            preferred_language=data.preferred_language.value,
            address=data.address,
            do_not_call=data.do_not_call,
        )
        self.session.add(customer)
        self.session.flush()
        return customer

    def get_customer(self, customer_id: uuid.UUID) -> Customer | None:
        return self.session.get(Customer, customer_id)

    def mark_do_not_call(self, customer_id: uuid.UUID) -> Customer:
        """Persist opt-out flag without automatically cancelling any visit."""
        customer = self.session.get(Customer, customer_id)
        if customer is None:
            raise ValueError(f"Customer {customer_id} not found.")
        customer.do_not_call = True
        self.session.flush()
        return customer

    # ------------------------------------------------------------------
    # Technicians
    # ------------------------------------------------------------------
    def upsert_technician(self, data: TechnicianCreate) -> Technician:
        existing = self.session.scalar(
            select(Technician).where(Technician.name == data.name)
        )
        if existing is not None:
            existing.specialization = data.specialization
            existing.availability_status = data.availability_status.value
            self.session.flush()
            return existing

        tech = Technician(
            technician_id=data.technician_id or uuid.uuid4(),
            name=data.name,
            specialization=data.specialization,
            availability_status=data.availability_status.value,
        )
        self.session.add(tech)
        self.session.flush()
        return tech

    def list_eligible_technicians(self, appliance_type: str) -> list[Technician]:
        """Return available technicians whose specialization covers appliance_type."""
        stmt = select(Technician).where(
            and_(
                Technician.availability_status == TechnicianAvailability.AVAILABLE.value,
                Technician.specialization.any(appliance_type),
            )
        )
        return list(self.session.scalars(stmt))

    # ------------------------------------------------------------------
    # Visits
    # ------------------------------------------------------------------
    def upsert_visit(self, data: VisitCreate) -> Visit:
        if data.visit_id is not None:
            existing = self.session.get(Visit, data.visit_id)
            if existing is not None:
                existing.customer_id = data.customer_id
                existing.appliance_type = data.appliance_type
                existing.scheduled_date = data.scheduled_date
                existing.status = data.status.value
                existing.original_time_slot = data.original_time_slot.value
                existing.updated_at = ist_now()
                self.session.flush()
                return existing

        visit = Visit(
            visit_id=data.visit_id or uuid.uuid4(),
            customer_id=data.customer_id,
            appliance_type=data.appliance_type,
            scheduled_date=data.scheduled_date,
            status=data.status.value,
            original_time_slot=data.original_time_slot.value,
        )
        self.session.add(visit)
        self.session.flush()
        return visit

    def get_visit(self, visit_id: uuid.UUID) -> Visit | None:
        return self.session.get(Visit, visit_id)

    def update_visit_status(self, visit_id: uuid.UUID, status: VisitStatus) -> Visit:
        visit = self.session.get(Visit, visit_id)
        if visit is None:
            raise ValueError(f"Visit {visit_id} not found.")
        visit.status = status.value
        visit.updated_at = ist_now()
        self.session.flush()
        return visit

    # ------------------------------------------------------------------
    # Waiting List
    # ------------------------------------------------------------------
    def upsert_waiting_entry(self, data: WaitingListCreate) -> WaitingListEntry:
        if data.waiting_id is not None:
            existing = self.session.get(WaitingListEntry, data.waiting_id)
            if existing is not None:
                existing.customer_id = data.customer_id
                existing.appliance_type = data.appliance_type
                existing.preferred_date = data.preferred_date
                existing.preferred_time_slot = data.preferred_time_slot.value
                existing.priority = data.priority.value
                existing.status = data.status.value
                self.session.flush()
                return existing

        entry = WaitingListEntry(
            waiting_id=data.waiting_id or uuid.uuid4(),
            customer_id=data.customer_id,
            appliance_type=data.appliance_type,
            preferred_date=data.preferred_date,
            preferred_time_slot=data.preferred_time_slot.value,
            priority=data.priority.value,
            status=data.status.value,
        )
        self.session.add(entry)
        self.session.flush()
        return entry

    # ------------------------------------------------------------------
    # Call Responses
    # ------------------------------------------------------------------
    def log_call_response(self, data: CallResponseCreate) -> CallResponse:
        existing = self.session.scalar(
            select(CallResponse).where(
                and_(
                    CallResponse.visit_id == data.visit_id,
                    CallResponse.attempt_number == data.attempt_number,
                )
            )
        )
        if existing is not None:
            return existing

        record = CallResponse(
            response_id=data.response_id or uuid.uuid4(),
            visit_id=data.visit_id,
            response=data.response,
            response_status=data.response_status.value,
            attempt_number=data.attempt_number,
        )
        self.session.add(record)
        self.session.flush()
        return record

    # ------------------------------------------------------------------
    # Authoritative Schedule Allocations (final_schedule)
    # ------------------------------------------------------------------
    def allocate_slot(self, data: ScheduleAllocationCreate) -> FinalSchedule:
        """Allocate a technician-date-slot in final_schedule.

        Relies on PostgreSQL unique constraints to prevent double-booking
        even under concurrent transactions.
        """
        allocation = FinalSchedule(
            schedule_id=data.schedule_id or uuid.uuid4(),
            visit_id=data.visit_id,
            technician_id=data.technician_id,
            scheduled_date=data.scheduled_date,
            time_slot=data.time_slot.value,
        )
        try:
            self.session.add(allocation)
            self.session.flush()
        except IntegrityError as exc:
            raise SchedulingConflictError(
                f"Slot conflict for technician={data.technician_id}, "
                f"date={data.scheduled_date}, slot={data.time_slot.value} "
                f"or visit={data.visit_id}."
            ) from exc
        return allocation

    def cancel_visit_and_release_slot(self, visit_id: uuid.UUID) -> Visit:
        """Cancel a visit and release its allocated slot in final_schedule."""
        visit = self.session.get(Visit, visit_id)
        if visit is None:
            raise ValueError(f"Visit {visit_id} not found.")
        visit.status = VisitStatus.CANCELLED.value
        visit.updated_at = ist_now()
        self.session.execute(
            delete(FinalSchedule).where(FinalSchedule.visit_id == visit_id)
        )
        self.session.flush()
        return visit

    def reschedule_visit(
        self,
        visit_id: uuid.UUID,
        new_technician_id: uuid.UUID,
        new_date: date,
        new_time_slot: TimeSlot,
    ) -> FinalSchedule:
        """Reserve a new valid slot BEFORE releasing the old one within a transaction.

        Uses DEFERRABLE INITIALLY DEFERRED UNIQUE(visit_id) so that the new slot
        is validated and inserted first; only after it succeeds is the old row
        deleted. Any failure rolls back the entire transaction atomically.
        """
        visit = self.session.get(Visit, visit_id)
        if visit is None:
            raise ValueError(f"Visit {visit_id} not found.")

        old_allocation = self.session.scalar(
            select(FinalSchedule).where(FinalSchedule.visit_id == visit_id)
        )

        # Step 1: Reserve the new slot first (immediate check on tech+date+slot)
        new_allocation = FinalSchedule(
            schedule_id=uuid.uuid4(),
            visit_id=visit_id,
            technician_id=new_technician_id,
            scheduled_date=new_date,
            time_slot=new_time_slot.value,
        )
        try:
            self.session.add(new_allocation)
            self.session.flush()
        except IntegrityError as exc:
            raise SchedulingConflictError(
                f"Target slot ({new_technician_id}, {new_date}, {new_time_slot.value}) "
                "is already booked."
            ) from exc

        # Step 2: Release the old slot now that the new slot is reserved
        if old_allocation is not None:
            self.session.delete(old_allocation)

        visit.scheduled_date = new_date
        visit.status = VisitStatus.CONFIRMED.value
        visit.updated_at = ist_now()
        self.session.flush()
        return new_allocation

    def get_schedule_for_date(self, target_date: date) -> list[FinalSchedule]:
        """Return all allocations for a given date with technician and visit details."""
        stmt = (
            select(FinalSchedule)
            .options(
                joinedload(FinalSchedule.technician),
                joinedload(FinalSchedule.visit).joinedload(Visit.customer),
            )
            .where(FinalSchedule.scheduled_date == target_date)
            .order_by(FinalSchedule.technician_id, FinalSchedule.time_slot)
        )
        return list(self.session.scalars(stmt))
