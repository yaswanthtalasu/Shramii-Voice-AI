"""Real PostgreSQL Customer Registration, Booking, and Safe Audit Service."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import date

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.constants import (
    Language,
    TechnicianAvailability,
    TimeSlot,
    VisitStatus,
    WaitingListPriority,
    WaitingListStatus,
)
from app.database.models.tables import (
    Customer,
    FinalSchedule,
    Visit,
    WaitingListEntry,
)
from app.database.repositories.postgres_repo import (
    PostgresRepository,
    SchedulingConflictError,
)
from app.schemas.postgres import (
    CustomerCreate,
    ScheduleAllocationCreate,
    TechnicianCreate,
    VisitCreate,
    WaitingListCreate,
)
from app.services.mock_data import (
    BOOKED_VISITS_SPEC,
    TECHNICIANS_SPEC,
    WAITING_LIST_SPEC,
    _det_uuid,
)
from app.services.scheduling_service import SchedulingService

SEEDED_CUSTOMER_IDS: frozenset[uuid.UUID] = frozenset(
    {_det_uuid(v.customer_key) for v in BOOKED_VISITS_SPEC}
    | {_det_uuid(w.customer_key) for w in WAITING_LIST_SPEC}
)
SEEDED_VISIT_IDS: frozenset[uuid.UUID] = frozenset(
    _det_uuid(v.key) for v in BOOKED_VISITS_SPEC
)


def is_seeded_mock_customer(customer_id: uuid.UUID) -> bool:
    """Return True only for deterministic Phase 1 benchmark mock customers."""
    return customer_id in SEEDED_CUSTOMER_IDS


def is_seeded_mock_visit(visit_id: uuid.UUID) -> bool:
    """Return True only for deterministic Phase 1 benchmark mock visits."""
    return visit_id in SEEDED_VISIT_IDS


def normalize_phone(raw_phone: str) -> str:
    """Normalize phone numbers to +91XXXXXXXXXX or E.164 to prevent duplicate identities."""
    cleaned = re.sub(r"[\s\-\(\)]+", "", (raw_phone or "").strip())
    if re.fullmatch(r"[6-9]\d{9}", cleaned):
        return f"+91{cleaned}"
    if re.fullmatch(r"91[6-9]\d{9}", cleaned):
        return f"+{cleaned}"
    if re.fullmatch(r"\+[1-9]\d{9,14}", cleaned):
        return cleaned
    raise ValueError(
        "Enter a valid 10-digit Indian mobile number or E.164 phone number (e.g. +919876543210)."
    )


def ensure_technicians_preloaded(session: Session) -> int:
    """Idempotently ensure the 3 specialized technicians exist (no mock customers seeded)."""
    repo = PostgresRepository(session)
    for tech_key, name, specs in TECHNICIANS_SPEC:
        repo.upsert_technician(
            TechnicianCreate(
                technician_id=_det_uuid(tech_key),
                name=name,
                specialization=specs,
                availability_status=TechnicianAvailability.AVAILABLE,
            )
        )
    session.flush()
    return len(TECHNICIANS_SPEC)


@dataclass(frozen=True)
class BookingOutcome:
    """Result of a transactional manual booking attempt."""

    created: bool
    message: str
    visit_id: uuid.UUID | None = None
    technician_name: str | None = None
    duplicate_detected: bool = False
    slot_full: bool = False
    available_alternatives: tuple[str, ...] = ()


class BookingService:
    """Transactional customer registration and appointment booking service."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.repo = PostgresRepository(session)
        self.scheduling = SchedulingService(session)

    def register_or_get_customer(
        self,
        *,
        name: str,
        phone_number: str,
        preferred_language: Language,
        address: str,
    ) -> tuple[Customer, bool]:
        """Find existing customer by normalized phone (no silent overwrite) or create new."""
        clean_name = (name or "").strip()
        clean_address = (address or "").strip()
        if len(clean_name) < 2:
            raise ValueError("Customer name must be at least 2 characters.")
        if len(clean_address) < 3:
            raise ValueError("Address / landmark must be at least 3 characters.")

        norm_phone = normalize_phone(phone_number)
        existing = self.session.scalar(
            select(Customer)
            .where(Customer.phone_number == norm_phone)
            .with_for_update()
        )
        if existing is not None:
            return existing, False

        customer = Customer(
            customer_id=uuid.uuid4(),
            name=clean_name,
            phone_number=norm_phone,
            preferred_language=preferred_language.value,
            address=clean_address,
            do_not_call=False,
        )
        self.session.add(customer)
        self.session.flush()
        return customer, True

    def create_booking(
        self,
        *,
        customer_id: uuid.UUID,
        appliance_type: str,
        scheduled_date: date,
        time_slot: TimeSlot,
    ) -> BookingOutcome:
        """Create a persisted visit + technician allocation inside a transaction."""
        customer = self.session.scalar(
            select(Customer)
            .where(Customer.customer_id == customer_id)
            .with_for_update()
        )
        if customer is None:
            raise ValueError(f"Customer {customer_id} not found.")

        existing_visit = self.session.scalar(
            select(Visit).where(
                and_(
                    Visit.customer_id == customer_id,
                    Visit.appliance_type == appliance_type,
                    Visit.scheduled_date == scheduled_date,
                    Visit.original_time_slot == time_slot.value,
                    Visit.status.not_in(
                        [VisitStatus.CANCELLED.value, VisitStatus.COMPLETED.value]
                    ),
                )
            )
        )
        if existing_visit is not None:
            return BookingOutcome(
                created=False,
                duplicate_detected=True,
                visit_id=existing_visit.visit_id,
                message=(
                    f"Duplicate booking prevented: {customer.name} already has an active "
                    f"{appliance_type} visit on {scheduled_date} ({time_slot.value})."
                ),
            )

        tech = self.scheduling.find_available_technician(
            appliance_type=appliance_type,
            target_date=scheduled_date,
            time_slot=time_slot,
        )
        if tech is None:
            alts = self.scheduling.list_alternative_slots(
                appliance_type=appliance_type,
                target_date=scheduled_date,
                exclude_slot=time_slot,
            )
            return BookingOutcome(
                created=False,
                slot_full=True,
                available_alternatives=tuple(alts),
                message=(
                    f"No available {appliance_type} technician for {scheduled_date} "
                    f"({time_slot.value})."
                ),
            )

        try:
            with self.session.begin_nested():
                visit = self.repo.upsert_visit(
                    VisitCreate(
                        visit_id=uuid.uuid4(),
                        customer_id=customer_id,
                        appliance_type=appliance_type,
                        scheduled_date=scheduled_date,
                        status=VisitStatus.PENDING_CONFIRMATION,
                        original_time_slot=time_slot,
                    )
                )
                self.repo.allocate_slot(
                    ScheduleAllocationCreate(
                        visit_id=visit.visit_id,
                        technician_id=tech.technician_id,
                        scheduled_date=scheduled_date,
                        time_slot=time_slot,
                    )
                )
        except SchedulingConflictError:
            alts = self.scheduling.list_alternative_slots(
                appliance_type=appliance_type,
                target_date=scheduled_date,
                exclude_slot=time_slot,
            )
            return BookingOutcome(
                created=False,
                slot_full=True,
                available_alternatives=tuple(alts),
                message=(
                    f"Slot {time_slot.value} was booked concurrently; choose an alternative "
                    "or add to waiting list."
                ),
            )

        return BookingOutcome(
            created=True,
            visit_id=visit.visit_id,
            technician_name=tech.name,
            message=(
                f"Booked {appliance_type} visit for {customer.name} on {scheduled_date} "
                f"({time_slot.value}) with {tech.name}."
            ),
        )

    def add_to_waiting_list(
        self,
        *,
        customer_id: uuid.UUID,
        appliance_type: str,
        preferred_date: date,
        preferred_time_slot: TimeSlot,
        priority: WaitingListPriority = WaitingListPriority.MEDIUM,
    ) -> tuple[WaitingListEntry, bool]:
        """Idempotently add customer to waiting_list without creating duplicate rows."""
        existing = self.session.scalar(
            select(WaitingListEntry).where(
                and_(
                    WaitingListEntry.customer_id == customer_id,
                    WaitingListEntry.appliance_type == appliance_type,
                    WaitingListEntry.preferred_date == preferred_date,
                    WaitingListEntry.preferred_time_slot == preferred_time_slot.value,
                    WaitingListEntry.status == WaitingListStatus.WAITING.value,
                )
            )
        )
        if existing is not None:
            return existing, False

        entry = self.repo.upsert_waiting_entry(
            WaitingListCreate(
                waiting_id=uuid.uuid4(),
                customer_id=customer_id,
                appliance_type=appliance_type,
                preferred_date=preferred_date,
                preferred_time_slot=preferred_time_slot,
                priority=priority,
                status=WaitingListStatus.WAITING,
            )
        )
        return entry, True

    def audit_database_records(self) -> dict[str, object]:
        """Safely audit provenance and potential duplicates without modifying any data."""
        customers = list(self.session.scalars(select(Customer)))
        visits = list(self.session.scalars(select(Visit)))
        allocations = list(self.session.scalars(select(FinalSchedule)))

        phone_groups: dict[str, list[uuid.UUID]] = {}
        for c in customers:
            try:
                norm = normalize_phone(c.phone_number)
            except ValueError:
                norm = c.phone_number
            phone_groups.setdefault(norm, []).append(c.customer_id)
        duplicate_phones = {k: v for k, v in phone_groups.items() if len(v) > 1}

        visit_keys: dict[tuple[uuid.UUID, str, date, str], list[uuid.UUID]] = {}
        for v in visits:
            if v.status in {VisitStatus.CANCELLED.value, VisitStatus.COMPLETED.value}:
                continue
            key = (v.customer_id, v.appliance_type, v.scheduled_date, v.original_time_slot)
            visit_keys.setdefault(key, []).append(v.visit_id)
        duplicate_active_visits = {
            str(k): [str(x) for x in ids] for k, ids in visit_keys.items() if len(ids) > 1
        }

        seeded_visits = sum(1 for v in visits if is_seeded_mock_visit(v.visit_id))
        user_visits = len(visits) - seeded_visits

        return {
            "total_customers": len(customers),
            "total_visits": len(visits),
            "seeded_mock_visits": seeded_visits,
            "user_created_visits": user_visits,
            "total_allocations": len(allocations),
            "duplicate_phone_groups": duplicate_phones,
            "duplicate_active_visits": duplicate_active_visits,
        }
