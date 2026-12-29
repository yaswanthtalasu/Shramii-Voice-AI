"""Real PostgreSQL integration tests for manual customer registration & booking."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.constants import Language, TimeSlot
from app.database.models.tables import Customer, FinalSchedule, Technician, Visit
from app.database.repositories.postgres_repo import PostgresRepository
from app.services.booking_service import (
    BookingService,
    ensure_technicians_preloaded,
)
from app.services.mock_data import get_tomorrow_ist, seed_postgres_data

pytestmark = pytest.mark.integration


def test_preload_technicians_does_not_seed_mock_customers(pg_session: Session) -> None:
    count = ensure_technicians_preloaded(pg_session)
    pg_session.commit()

    assert count == 3
    assert pg_session.scalar(select(func.count(Technician.technician_id))) == 3
    assert pg_session.scalar(select(func.count(Customer.customer_id))) == 0


def test_manual_registration_reuses_phone_and_prevents_duplicate_booking(
    pg_session: Session,
) -> None:
    ensure_technicians_preloaded(pg_session)
    pg_session.commit()

    svc = BookingService(pg_session)
    tomorrow = get_tomorrow_ist()

    cust1, created1 = svc.register_or_get_customer(
        name="Kavya Menon",
        phone_number="9876543210",
        preferred_language=Language.ENGLISH,
        address="14, MG Road, Bengaluru",
    )
    pg_session.commit()
    assert created1 is True
    assert cust1.phone_number == "+919876543210"

    # Second registration with formatted phone reuses existing customer without overwriting name
    cust2, created2 = svc.register_or_get_customer(
        name="Different Name",
        phone_number="+91 98765-43210",
        preferred_language=Language.HINDI,
        address="Other Address",
    )
    assert created2 is False
    assert cust2.customer_id == cust1.customer_id
    assert cust2.name == "Kavya Menon"

    # First booking succeeds
    out1 = svc.create_booking(
        customer_id=cust1.customer_id,
        appliance_type="AC",
        scheduled_date=tomorrow,
        time_slot=TimeSlot.SLOT_09_11,
    )
    pg_session.commit()
    assert out1.created is True
    assert out1.technician_name == "Rajesh Verma"

    # Duplicate active booking for same customer+appliance+date+slot is rejected
    out2 = svc.create_booking(
        customer_id=cust1.customer_id,
        appliance_type="AC",
        scheduled_date=tomorrow,
        time_slot=TimeSlot.SLOT_09_11,
    )
    assert out2.created is False
    assert out2.duplicate_detected is True
    assert pg_session.scalar(select(func.count(Visit.visit_id))) == 1
    assert pg_session.scalar(select(func.count(FinalSchedule.schedule_id))) == 1


def test_full_slot_offers_alternatives_and_waitlist_idempotency(
    pg_session: Session,
) -> None:
    pg_repo = PostgresRepository(pg_session)
    tomorrow = get_tomorrow_ist()
    seed_postgres_data(pg_repo, target_date=tomorrow)
    pg_session.commit()

    svc = BookingService(pg_session)
    cust, _ = svc.register_or_get_customer(
        name="Nikhil Rao",
        phone_number="+919811112222",
        preferred_language=Language.ENGLISH,
        address="Indiranagar 100ft Road",
    )
    # Rajesh Verma (AC) is fully booked in all 4 slots tomorrow
    out = svc.create_booking(
        customer_id=cust.customer_id,
        appliance_type="AC",
        scheduled_date=tomorrow,
        time_slot=TimeSlot.SLOT_09_11,
    )
    assert out.created is False
    assert out.slot_full is True

    entry1, added1 = svc.add_to_waiting_list(
        customer_id=cust.customer_id,
        appliance_type="AC",
        preferred_date=tomorrow,
        preferred_time_slot=TimeSlot.SLOT_09_11,
    )
    entry2, added2 = svc.add_to_waiting_list(
        customer_id=cust.customer_id,
        appliance_type="AC",
        preferred_date=tomorrow,
        preferred_time_slot=TimeSlot.SLOT_09_11,
    )
    pg_session.commit()
    assert added1 is True
    assert added2 is False
    assert entry1.waiting_id == entry2.waiting_id

    audit = svc.audit_database_records()
    assert audit["seeded_mock_visits"] == 10
    assert audit["user_created_visits"] == 0
    assert audit["duplicate_phone_groups"] == {}
