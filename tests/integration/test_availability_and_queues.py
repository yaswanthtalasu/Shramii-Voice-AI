"""Real PostgreSQL + MongoDB regression tests for Technician Availability and Queues."""

from __future__ import annotations

import os
from datetime import timedelta

import pytest
from pymongo.database import Database
from sqlalchemy.orm import Session
from streamlit.testing.v1 import AppTest

from app.constants import TechnicianAvailability, TimeSlot
from app.database.models.tables import Technician
from app.database.repositories.mongo_repo import MongoRepository
from app.database.repositories.postgres_repo import PostgresRepository
from app.schemas.mongodb import AgentDecisionLogDocument
from app.services.booking_service import ensure_technicians_preloaded
from app.services.mock_data import _det_uuid, get_tomorrow_ist, seed_postgres_data
from app.services.scheduling_service import SchedulingService

pytestmark = pytest.mark.integration


def test_availability_matrix_occupied_offline_cancel_reschedule_and_dates(
    pg_session: Session,
) -> None:
    pg_repo = PostgresRepository(pg_session)
    tomorrow = get_tomorrow_ist()
    seed_postgres_data(pg_repo, target_date=tomorrow)
    pg_session.commit()

    svc = SchedulingService(pg_session)

    # 1. Seeded tomorrow: 3 techs * 4 slots = 12 total; 10 booked, 2 available
    m0 = svc.get_availability_matrix(tomorrow)
    assert m0.total_slots == 12
    assert m0.booked_count == 10
    assert m0.available_count == 2
    assert m0.unavailable_count == 0

    # 2. Future unbooked date: all 12 slots available
    future_date = tomorrow + timedelta(days=5)
    m_future = svc.get_availability_matrix(future_date)
    assert m_future.booked_count == 0
    assert m_future.available_count == 12

    # 3. Offline technician (Vikram Kulkarni -> on_leave):
    #    Vikram has 3 booked slots (09-11, 11-13, 16-18) and 1 open slot (14-16).
    #    Open slot becomes Unavailable; reserved slots MUST stay Booked!
    vikram = pg_session.get(Technician, _det_uuid("tech_vikram"))
    assert vikram is not None
    vikram.availability_status = TechnicianAvailability.ON_LEAVE.value
    pg_session.commit()

    m_offline = svc.get_availability_matrix(tomorrow)
    assert m_offline.booked_count == 10
    assert m_offline.unavailable_count == 1
    assert m_offline.available_count == 1

    # Restore Vikram to available
    vikram.availability_status = TechnicianAvailability.AVAILABLE.value
    pg_session.commit()

    # 4. Reschedule visit_08 (Vikram 09:00-11:00 -> 14:00-16:00):
    #    09:00-11:00 becomes Available, 14:00-16:00 becomes Booked
    res = svc.reschedule_visit(
        visit_id=_det_uuid("visit_08"),
        new_date=tomorrow,
        new_time_slot=TimeSlot.SLOT_14_16,
    )
    pg_session.commit()
    assert res.action == "rescheduled"

    m_resched = svc.get_availability_matrix(tomorrow)
    vik_row = next(r for r in m_resched.rows if r.technician_name == "Vikram Kulkarni")
    assert vik_row.cells["09:00-11:00"].state == "available"
    assert vik_row.cells["14:00-16:00"].state == "booked"

    # 5. Cancel visit_09 (Vikram 11:00-13:00, no 11:00-13:00 waiting match):
    #    11:00-13:00 becomes Available
    cancel_res = svc.cancel_and_backfill(visit_id=_det_uuid("visit_09"))
    pg_session.commit()
    assert cancel_res.action == "cancelled"
    m_cancel = svc.get_availability_matrix(tomorrow)
    assert m_cancel.booked_count == 9
    assert m_cancel.available_count == 3


def test_apptest_availability_ignores_scope_filter_and_waiting_handoff_states(
    pg_session: Session,
    mongo_db: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    test_db_url = os.getenv("TEST_DATABASE_URL") or os.getenv("DATABASE_URL", "")
    test_mongo_db = os.getenv("TEST_MONGODB_DATABASE") or "shramii_voice_ai_test"
    monkeypatch.setenv("DATABASE_URL", test_db_url)
    monkeypatch.setenv("MONGODB_DATABASE", test_mongo_db)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    # 1. Empty waiting list & empty handoff state
    ensure_technicians_preloaded(pg_session)
    pg_session.commit()
    mongo_db["agent_decision_logs"].delete_many({})

    at_empty = AppTest.from_file("app/ui/streamlit_app.py", default_timeout=20)
    at_empty.run()
    assert not at_empty.exception
    info_texts = [i.value for i in at_empty.info]
    assert any("No customers are currently on the waiting list." in t for t in info_texts)
    assert any("No human handoffs logged yet." in t for t in info_texts)

    # 2. Populated state with 10 demo bookings + 4 waiting + 1 handoff log
    pg_repo = PostgresRepository(pg_session)
    tomorrow = get_tomorrow_ist()
    seed_postgres_data(pg_repo, target_date=tomorrow)
    pg_session.commit()

    MongoRepository(mongo_db).insert_decision_log(
        AgentDecisionLogDocument(
            visit_id=str(_det_uuid("visit_05")),
            agent_name="DetailAgent",
            action="human_handoff",
            decision_reason="Customer reported burning smell from refrigerator.",
            human_handoff_required=True,
        )
    )

    at_pop = AppTest.from_file("app/ui/streamlit_app.py", default_timeout=20)
    at_pop.run()
    assert not at_pop.exception

    # Switch Booking View to "User-Created Only" -> Availability metrics must STILL reflect all 10 demo bookings!
    booking_radio = next(r for r in at_pop.sidebar.radio if r.label == "Booking View")
    booking_radio.set_value("User-Created Only").run()
    assert not at_pop.exception

    metric_map = {m.label: m.value for m in at_pop.metric}
    assert metric_map["Booked Slots"] == "10"
    assert metric_map["Available Slots"] == "2"
    assert metric_map["Total Capacity"] == "12"
