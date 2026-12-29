"""Deterministic Python scheduling service for Phase 3 Decision Agent.

All mutations execute inside PostgreSQL transactions using row locks
(SELECT ... FOR UPDATE) and SAVEPOINTs (begin_nested) around contested
allocations so a conflict never poisons the session or leaves orphan rows.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date

from sqlalchemy import and_, case, select
from sqlalchemy.orm import Session, joinedload

from app.constants import (
    TechnicianAvailability,
    TimeSlot,
    VALID_TIME_SLOTS,
    VisitStatus,
    WaitingListPriority,
    WaitingListStatus,
)
from app.database.models.tables import (
    FinalSchedule,
    Technician,
    Visit,
    WaitingListEntry,
)
from app.database.repositories.postgres_repo import (
    PostgresRepository,
    SchedulingConflictError,
)
from app.schemas.postgres import ScheduleAllocationCreate, VisitCreate


@dataclass(frozen=True)
class DecisionOutcome:
    """Structured result of a deterministic scheduling decision."""

    action: str
    visit_status: str
    scheduling_completed: bool
    reason: str
    human_handoff_required: bool = False
    available_alternatives: tuple[str, ...] = ()
    backfilled_waiting_id: str | None = None
    backfilled_visit_id: str | None = None


@dataclass(frozen=True)
class AvailabilityCell:
    """Read-only status of a single (technician, date, time_slot) cell."""

    time_slot: str
    state: str  # "available" | "booked" | "unavailable"
    display_text: str
    appliance_type: str | None = None
    customer_name: str | None = None


@dataclass(frozen=True)
class TechnicianAvailabilityRow:
    """Read-only availability row for one technician on a given date."""

    technician_id: str
    technician_name: str
    specialization: tuple[str, ...]
    operational_status: str
    cells: dict[str, AvailabilityCell]


@dataclass(frozen=True)
class AvailabilityMatrix:
    """Full-width read-only availability matrix across ALL persisted allocations."""

    target_date: date
    rows: tuple[TechnicianAvailabilityRow, ...]
    available_count: int
    booked_count: int
    unavailable_count: int
    total_slots: int


class SchedulingService:
    """Deterministic scheduling & waiting-list backfill engine backed by PostgreSQL."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.repo = PostgresRepository(session)

    def _lock_visit(self, visit_id: uuid.UUID) -> Visit | None:
        """Acquire FOR UPDATE lock on the target visit row to serialize mutations."""
        return self.session.scalar(
            select(Visit).where(Visit.visit_id == visit_id).with_for_update()
        )

    def find_available_technician(
        self,
        *,
        appliance_type: str,
        target_date: date,
        time_slot: TimeSlot,
    ) -> Technician | None:
        """Return an available, specialized technician free for (target_date, time_slot)."""
        occupied_subq = select(FinalSchedule.technician_id).where(
            and_(
                FinalSchedule.scheduled_date == target_date,
                FinalSchedule.time_slot == time_slot.value,
            )
        )
        stmt = (
            select(Technician)
            .where(
                and_(
                    Technician.availability_status == TechnicianAvailability.AVAILABLE.value,
                    Technician.specialization.any(appliance_type),
                    Technician.technician_id.not_in(occupied_subq),
                )
            )
            .order_by(Technician.name.asc())
            .limit(1)
        )
        return self.session.scalar(stmt)

    def list_alternative_slots(
        self,
        *,
        appliance_type: str,
        target_date: date,
        exclude_slot: TimeSlot | None = None,
    ) -> list[str]:
        """Return non-full slots for (target_date, appliance_type) without auto-booking."""
        alternatives: list[str] = []
        for slot_str in VALID_TIME_SLOTS:
            slot = TimeSlot(slot_str)
            if exclude_slot is not None and slot == exclude_slot:
                continue
            if (
                self.find_available_technician(
                    appliance_type=appliance_type,
                    target_date=target_date,
                    time_slot=slot,
                )
                is not None
            ):
                alternatives.append(slot_str)
        return alternatives

    def get_availability_matrix(self, target_date: date) -> AvailabilityMatrix:
        """Build read-only technician slot matrix from ALL persisted FinalSchedule rows.

        Computes capacity across all records (including demo records) regardless of UI
        visibility filters, and never marks a reserved or offline slot as available.
        """
        technicians = list(
            self.session.scalars(select(Technician).order_by(Technician.name.asc()))
        )
        allocations = list(
            self.session.scalars(
                select(FinalSchedule)
                .options(joinedload(FinalSchedule.visit).joinedload(Visit.customer))
                .where(FinalSchedule.scheduled_date == target_date)
            )
        )
        alloc_map: dict[tuple[uuid.UUID, str], FinalSchedule] = {
            (a.technician_id, a.time_slot): a for a in allocations
        }

        rows: list[TechnicianAvailabilityRow] = []
        avail_count = 0
        booked_count = 0
        unavail_count = 0

        for tech in technicians:
            cells: dict[str, AvailabilityCell] = {}
            is_tech_available = (
                tech.availability_status == TechnicianAvailability.AVAILABLE.value
            )
            for slot_str in VALID_TIME_SLOTS:
                alloc = alloc_map.get((tech.technician_id, slot_str))
                if alloc is not None:
                    booked_count += 1
                    appliance = alloc.visit.appliance_type if alloc.visit else "Service"
                    cust_name = (
                        alloc.visit.customer.name
                        if alloc.visit and alloc.visit.customer
                        else "Assigned"
                    )
                    cells[slot_str] = AvailabilityCell(
                        time_slot=slot_str,
                        state="booked",
                        display_text=f"Booked — {appliance} ({cust_name})",
                        appliance_type=appliance,
                        customer_name=cust_name,
                    )
                elif not is_tech_available:
                    unavail_count += 1
                    status_label = tech.availability_status.replace("_", " ").title()
                    cells[slot_str] = AvailabilityCell(
                        time_slot=slot_str,
                        state="unavailable",
                        display_text=f"Unavailable ({status_label})",
                    )
                else:
                    avail_count += 1
                    cells[slot_str] = AvailabilityCell(
                        time_slot=slot_str,
                        state="available",
                        display_text="Available",
                    )

            rows.append(
                TechnicianAvailabilityRow(
                    technician_id=str(tech.technician_id),
                    technician_name=tech.name,
                    specialization=tuple(tech.specialization),
                    operational_status=tech.availability_status,
                    cells=cells,
                )
            )

        return AvailabilityMatrix(
            target_date=target_date,
            rows=tuple(rows),
            available_count=avail_count,
            booked_count=booked_count,
            unavailable_count=unavail_count,
            total_slots=len(technicians) * len(VALID_TIME_SLOTS),
        )

    def confirm_visit(
        self,
        *,
        visit_id: uuid.UUID,
        requested_slot: TimeSlot | None = None,
    ) -> DecisionOutcome:
        """Confirm an unchanged visit, or route to reschedule if slot differs."""
        visit = self._lock_visit(visit_id)
        if visit is None:
            return DecisionOutcome(
                action="human_handoff",
                visit_status=VisitStatus.HUMAN_HANDOFF.value,
                scheduling_completed=False,
                reason=f"Visit {visit_id} not found; escalated to human.",
                human_handoff_required=True,
            )

        if visit.status in {VisitStatus.CANCELLED.value, VisitStatus.COMPLETED.value}:
            return DecisionOutcome(
                action="already_terminal",
                visit_status=visit.status,
                scheduling_completed=False,
                reason=f"Visit already in terminal state '{visit.status}'; no mutation.",
            )

        alloc = self.session.scalar(
            select(FinalSchedule).where(FinalSchedule.visit_id == visit_id)
        )
        if alloc is None:
            self.repo.update_visit_status(visit_id, VisitStatus.HUMAN_HANDOFF)
            return DecisionOutcome(
                action="human_handoff",
                visit_status=VisitStatus.HUMAN_HANDOFF.value,
                scheduling_completed=False,
                reason="No active slot allocation found to confirm; escalated to human.",
                human_handoff_required=True,
            )

        if requested_slot is not None and requested_slot.value != alloc.time_slot:
            return self.reschedule_visit(
                visit_id=visit_id,
                new_date=visit.scheduled_date,
                new_time_slot=requested_slot,
            )

        self.repo.update_visit_status(visit_id, VisitStatus.CONFIRMED)
        return DecisionOutcome(
            action="confirmed",
            visit_status=VisitStatus.CONFIRMED.value,
            scheduling_completed=True,
            reason=f"Confirmed visit {visit_id} in slot {alloc.time_slot}.",
        )

    def reschedule_visit(
        self,
        *,
        visit_id: uuid.UUID,
        new_date: date,
        new_time_slot: TimeSlot,
    ) -> DecisionOutcome:
        """Reschedule atomically inside a savepoint; preserve old booking on any conflict."""
        visit = self._lock_visit(visit_id)
        if visit is None:
            return DecisionOutcome(
                action="human_handoff",
                visit_status=VisitStatus.HUMAN_HANDOFF.value,
                scheduling_completed=False,
                reason=f"Visit {visit_id} not found for reschedule.",
                human_handoff_required=True,
            )

        if visit.status in {VisitStatus.CANCELLED.value, VisitStatus.COMPLETED.value}:
            return DecisionOutcome(
                action="already_terminal",
                visit_status=visit.status,
                scheduling_completed=False,
                reason=f"Visit already in terminal state '{visit.status}'; reschedule skipped.",
            )

        existing_alloc = self.session.scalar(
            select(FinalSchedule).where(FinalSchedule.visit_id == visit_id)
        )
        if (
            existing_alloc is not None
            and existing_alloc.scheduled_date == new_date
            and existing_alloc.time_slot == new_time_slot.value
        ):
            self.repo.update_visit_status(visit_id, VisitStatus.CONFIRMED)
            return DecisionOutcome(
                action="confirmed",
                visit_status=VisitStatus.CONFIRMED.value,
                scheduling_completed=True,
                reason=f"Visit {visit_id} is already allocated to {new_time_slot.value}; confirmed idempotently.",
            )

        tech = self.find_available_technician(
            appliance_type=visit.appliance_type,
            target_date=new_date,
            time_slot=new_time_slot,
        )
        if tech is None:
            alternatives = self.list_alternative_slots(
                appliance_type=visit.appliance_type,
                target_date=new_date,
                exclude_slot=new_time_slot,
            )
            self.repo.update_visit_status(visit_id, VisitStatus.RESCHEDULE_REQUESTED)
            return DecisionOutcome(
                action="offer_alternatives",
                visit_status=VisitStatus.RESCHEDULE_REQUESTED.value,
                scheduling_completed=False,
                reason=(
                    f"Requested slot {new_time_slot.value} is full for {visit.appliance_type}; "
                    "preserved original booking and returned available alternatives."
                ),
                human_handoff_required=len(alternatives) == 0,
                available_alternatives=tuple(alternatives),
            )

        try:
            with self.session.begin_nested():
                self.repo.reschedule_visit(
                    visit_id=visit_id,
                    new_technician_id=tech.technician_id,
                    new_date=new_date,
                    new_time_slot=new_time_slot,
                )
        except SchedulingConflictError as exc:
            # Savepoint rolled back cleanly; outer session remains usable for querying alternatives
            alternatives = self.list_alternative_slots(
                appliance_type=visit.appliance_type,
                target_date=new_date,
                exclude_slot=new_time_slot,
            )
            return DecisionOutcome(
                action="reschedule_conflict",
                visit_status=visit.status,
                scheduling_completed=False,
                reason=f"Slot conflict during reschedule ({exc}); original booking preserved.",
                human_handoff_required=len(alternatives) == 0,
                available_alternatives=tuple(alternatives),
            )

        return DecisionOutcome(
            action="rescheduled",
            visit_status=VisitStatus.CONFIRMED.value,
            scheduling_completed=True,
            reason=f"Rescheduled visit {visit_id} to {new_date} {new_time_slot.value} with {tech.name}.",
        )

    def cancel_and_backfill(self, *, visit_id: uuid.UUID) -> DecisionOutcome:
        """Cancel visit, release its slot, and backfill the freed technician slot atomically.

        Waiting-list selection order:
          1. priority: high > medium > low
          2. FIFO: created_at ASC
          3. stable tie-break: waiting_id ASC
        Skips opted-out customers (do_not_call=True) and fills the genuinely freed
        technician slot when eligible. Uses savepoints + FOR UPDATE SKIP LOCKED.
        """
        visit = self._lock_visit(visit_id)
        if visit is None:
            return DecisionOutcome(
                action="human_handoff",
                visit_status=VisitStatus.HUMAN_HANDOFF.value,
                scheduling_completed=False,
                reason=f"Visit {visit_id} not found for cancellation.",
                human_handoff_required=True,
            )

        if visit.status == VisitStatus.CANCELLED.value:
            return DecisionOutcome(
                action="already_cancelled",
                visit_status=VisitStatus.CANCELLED.value,
                scheduling_completed=False,
                reason=f"Visit {visit_id} was already cancelled; no duplicate release.",
            )

        alloc = self.session.scalar(
            select(FinalSchedule).where(FinalSchedule.visit_id == visit_id)
        )
        freed_date = alloc.scheduled_date if alloc else visit.scheduled_date
        freed_slot = TimeSlot(alloc.time_slot) if alloc else TimeSlot(visit.original_time_slot)
        freed_tech_id = alloc.technician_id if alloc else None

        self.repo.cancel_visit_and_release_slot(visit_id)

        freed_tech = (
            self.session.get(Technician, freed_tech_id)
            if freed_tech_id is not None
            else None
        )
        if (
            freed_tech is None
            or freed_tech.availability_status != TechnicianAvailability.AVAILABLE.value
        ):
            return DecisionOutcome(
                action="cancelled",
                visit_status=VisitStatus.CANCELLED.value,
                scheduling_completed=True,
                reason=(
                    f"Cancelled visit {visit_id} and released {freed_slot.value}; "
                    "no available freed technician for backfill."
                ),
            )

        priority_rank = case(
            (WaitingListEntry.priority == WaitingListPriority.HIGH.value, 1),
            (WaitingListEntry.priority == WaitingListPriority.MEDIUM.value, 2),
            else_=3,
        )
        candidates_stmt = (
            select(WaitingListEntry)
            .options(joinedload(WaitingListEntry.customer))
            .where(
                and_(
                    WaitingListEntry.status == WaitingListStatus.WAITING.value,
                    WaitingListEntry.preferred_date == freed_date,
                    WaitingListEntry.preferred_time_slot == freed_slot.value,
                )
            )
            .order_by(
                priority_rank.asc(),
                WaitingListEntry.created_at.asc(),
                WaitingListEntry.waiting_id.asc(),
            )
            .with_for_update(of=WaitingListEntry, skip_locked=True)
        )
        candidates = list(self.session.scalars(candidates_stmt))

        for entry in candidates:
            if entry.customer is not None and entry.customer.do_not_call:
                continue
            if entry.appliance_type not in freed_tech.specialization:
                continue

            try:
                with self.session.begin_nested():
                    new_visit = self.repo.upsert_visit(
                        VisitCreate(
                            visit_id=uuid.uuid4(),
                            customer_id=entry.customer_id,
                            appliance_type=entry.appliance_type,
                            scheduled_date=freed_date,
                            status=VisitStatus.CONFIRMED,
                            original_time_slot=freed_slot,
                        )
                    )
                    self.repo.allocate_slot(
                        ScheduleAllocationCreate(
                            visit_id=new_visit.visit_id,
                            technician_id=freed_tech.technician_id,
                            scheduled_date=freed_date,
                            time_slot=freed_slot,
                        )
                    )
                    entry.status = WaitingListStatus.ALLOCATED.value
                    self.session.flush()
            except SchedulingConflictError:
                # Savepoint rolled back cleanly: no orphan confirmed visit left behind
                continue

            return DecisionOutcome(
                action="cancelled_and_backfilled",
                visit_status=VisitStatus.CANCELLED.value,
                scheduling_completed=True,
                reason=(
                    f"Cancelled visit {visit_id} (freed {freed_slot.value}); "
                    f"backfilled waiting_id={entry.waiting_id} with {freed_tech.name}."
                ),
                backfilled_waiting_id=str(entry.waiting_id),
                backfilled_visit_id=str(new_visit.visit_id),
            )

        return DecisionOutcome(
            action="cancelled",
            visit_status=VisitStatus.CANCELLED.value,
            scheduling_completed=True,
            reason=(
                f"Cancelled visit {visit_id} and released {freed_slot.value} "
                f"(tech={freed_tech.name}); no eligible waiting-list match."
            ),
        )
