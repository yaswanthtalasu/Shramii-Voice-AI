"""Integration tests against a real PostgreSQL instance."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.constants import TimeSlot, VisitStatus
from app.database.models.tables import (
    Customer,
    FinalSchedule,
    Technician,
    Visit,
    WaitingListEntry,
)
from app.database.repositories.postgres_repo import (
    PostgresRepository,
    SchedulingConflictError,
)
from app.schemas.postgres import ScheduleAllocationCreate
from app.services.mock_data import get_tomorrow_ist, seed_postgres_data

pytestmark = pytest.mark.integration


def test_seed_counts_foreign_keys_and_idempotency(pg_session: Session) -> None:
    repo = PostgresRepository(pg_session)
    tomorrow = get_tomorrow_ist()

    seed_postgres_data(repo, target_date=tomorrow)
    pg_session.commit()

    # Run a second time to verify idempotency (no duplicate records)
    seed_postgres_data(repo, target_date=tomorrow)
    pg_session.commit()

    assert pg_session.scalar(select(func.count(Technician.technician_id))) == 3
    assert pg_session.scalar(select(func.count(Visit.visit_id))) == 10
    assert pg_session.scalar(select(func.count(WaitingListEntry.waiting_id))) == 4
    assert pg_session.scalar(select(func.count(Customer.customer_id))) == 14
    assert pg_session.scalar(select(func.count(FinalSchedule.schedule_id))) == 10

    # Verify foreign-key integrity
    allocations = list(pg_session.scalars(select(FinalSchedule)))
    for alloc in allocations:
        assert alloc.visit is not None
        assert alloc.technician is not None
        assert alloc.visit.customer is not None


def test_prevent_double_booked_technician_slot(pg_session: Session) -> None:
    repo = PostgresRepository(pg_session)
    tomorrow = get_tomorrow_ist()
    seed_postgres_data(repo, target_date=tomorrow)
    pg_session.commit()

    existing_alloc = pg_session.scalar(select(FinalSchedule).limit(1))
    assert existing_alloc is not None

    # Create a new visit and attempt to book the exact same technician+date+slot
    customer = pg_session.scalar(select(Customer).limit(1))
    assert customer is not None
    extra_visit = Visit(
        visit_id=uuid.uuid4(),
        customer_id=customer.customer_id,
        appliance_type="AC",
        scheduled_date=tomorrow,
        status=VisitStatus.PENDING_CONFIRMATION.value,
        original_time_slot=existing_alloc.time_slot,
    )
    pg_session.add(extra_visit)
    pg_session.commit()

    with pytest.raises(SchedulingConflictError):
        repo.allocate_slot(
            ScheduleAllocationCreate(
                visit_id=extra_visit.visit_id,
                technician_id=existing_alloc.technician_id,
                scheduled_date=existing_alloc.scheduled_date,
                time_slot=TimeSlot(existing_alloc.time_slot),
            )
        )


def test_atomic_rollback_when_reschedule_fails(
    pg_session_factory: sessionmaker[Session],
    pg_session: Session,
) -> None:
    repo = PostgresRepository(pg_session)
    tomorrow = get_tomorrow_ist()
    seed_postgres_data(repo, target_date=tomorrow)
    pg_session.commit()

    allocations = list(pg_session.scalars(select(FinalSchedule).limit(2)))
    assert len(allocations) == 2
    target_visit_id = allocations[0].visit_id
    original_tech_id = allocations[0].technician_id
    original_slot = allocations[0].time_slot
    occupied_tech_id = allocations[1].technician_id
    occupied_slot = allocations[1].time_slot

    # Attempt reschedule into an already-occupied slot in a fresh transaction
    tx_session = pg_session_factory()
    try:
        tx_repo = PostgresRepository(tx_session)
        with pytest.raises(SchedulingConflictError):
            tx_repo.reschedule_visit(
                visit_id=target_visit_id,
                new_technician_id=occupied_tech_id,
                new_date=tomorrow,
                new_time_slot=TimeSlot(occupied_slot),
            )
        tx_session.rollback()
    finally:
        tx_session.close()

    # Verify original allocation and visit state remain completely intact
    pg_session.expire_all()
    preserved = pg_session.scalar(
        select(FinalSchedule).where(FinalSchedule.visit_id == target_visit_id)
    )
    assert preserved is not None
    assert preserved.technician_id == original_tech_id
    assert preserved.time_slot == original_slot


def test_customer_opt_out_persists_without_cancelling_visit(pg_session: Session) -> None:
    repo = PostgresRepository(pg_session)
    tomorrow = get_tomorrow_ist()
    seed_postgres_data(repo, target_date=tomorrow)
    pg_session.commit()

    visit = pg_session.scalar(select(Visit).limit(1))
    assert visit is not None
    original_status = visit.status

    repo.mark_do_not_call(visit.customer_id)
    pg_session.commit()

    pg_session.expire_all()
    refreshed_customer = repo.get_customer(visit.customer_id)
    refreshed_visit = repo.get_visit(visit.visit_id)
    assert refreshed_customer is not None
    assert refreshed_customer.do_not_call is True
    assert refreshed_visit is not None
    assert refreshed_visit.status == original_status
    assert refreshed_visit.status != VisitStatus.CANCELLED.value
