"""Real PostgreSQL + MongoDB integration tests for Phase 3 Decision Agent & Scheduling."""

from __future__ import annotations

import uuid

import pytest
from pymongo.database import Database
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.constants import (
    TimeSlot,
    VisitStatus,
    WaitingListStatus,
)
from app.database.models.tables import (
    Customer,
    FinalSchedule,
    Visit,
    WaitingListEntry,
)
from app.database.repositories.mongo_repo import MongoRepository
from app.database.repositories.postgres_repo import PostgresRepository
from app.schemas.conversation import DetailExtractionResult
from app.services.mock_data import _det_uuid, get_tomorrow_ist, seed_postgres_data
from app.services.ports import DetailExtractorLLM
from app.services.scheduling_service import SchedulingService
from app.workflows.appointment_graph import build_end_to_end_graph
from app.workflows.phase2_graph import ConversationState

pytestmark = pytest.mark.integration


class _FixedLLM(DetailExtractorLLM):
    def __init__(self, result: DetailExtractionResult) -> None:
        self._result = result

    def extract(self, **kwargs) -> DetailExtractionResult:
        return self._result


class _FailingMongoRepo:
    def upsert_call_transcript(self, doc):
        raise RuntimeError("Simulated MongoDB outage after PG commit")

    def get_call_transcript(self, conversation_id):
        return None

    def upsert_extracted_details(self, doc):
        return doc.to_mongo()

    def insert_decision_log(self, doc):
        raise RuntimeError("Simulated MongoDB outage after PG commit")


def test_end_to_end_confirm_persists_decision_agent_audit_and_run_id(
    pg_session: Session, mongo_db: Database
) -> None:
    pg_repo = PostgresRepository(pg_session)
    mongo_repo = MongoRepository(mongo_db)
    tomorrow = get_tomorrow_ist()
    seed_postgres_data(pg_repo, target_date=tomorrow)
    pg_session.commit()

    visit_id = _det_uuid("visit_01")
    cust_id = _det_uuid("cust_01")
    run_id = f"run-e2e-{uuid.uuid4().hex[:8]}"
    scheduling = SchedulingService(pg_session)
    graph = build_end_to_end_graph(
        pg_repo=pg_repo,
        mongo_repo=mongo_repo,
        detail_llm=_FixedLLM(
            DetailExtractionResult(
                appliance_issue="AC blowing warm air",
                landmark="Near Indiranagar Metro",
                preferred_time_slot=TimeSlot.SLOT_09_11,
            )
        ),
        scheduling_service=scheduling,
    )

    state: ConversationState = {
        "run_id": run_id,
        "conversation_id": f"e2e-{uuid.uuid4()}",
        "visit_id": str(visit_id),
        "customer_id": str(cust_id),
        "customer_name": "Aarav Sharma",
        "appliance_type": "AC",
        "scheduled_date": tomorrow.isoformat(),
        "original_time_slot": "09:00-11:00",
        "language": "en",
        "customer_inputs": ["1", "AC blowing warm air near Indiranagar Metro, 09:00-11:00"],
        "turn_index": 0,
        "processed_turn_ids": [],
        "call_attempts": 0,
        "max_call_attempts": 3,
        "clarification_attempts": 0,
        "max_clarification_attempts": 2,
        "collected_details": {},
        "messages": [],
        "human_handoff_required": False,
    }
    res = graph.invoke(state)
    pg_session.commit()

    assert res["terminal_status"] == "confirmed"
    assert res["decision_handoff_payload"]["scheduling_completed"] is True
    assert pg_repo.get_visit(visit_id).status == VisitStatus.CONFIRMED.value

    logs = mongo_repo.get_decision_logs_by_visit(str(visit_id))
    assert any(
        log["agent_name"] == "Phase3DecisionAgent"
        and log["action"] == "confirmed"
        and run_id in log["decision_reason"]
        for log in logs
    )

    # Verify tomorrow's schedule SQL query runs cleanly against real PostgreSQL
    rows = pg_session.execute(
        text(
            """
            SELECT t.name AS technician_name, COUNT(fs.schedule_id) AS total_visits
            FROM final_schedule fs
            JOIN technicians t ON t.technician_id = fs.technician_id
            WHERE fs.scheduled_date = :target_date
            GROUP BY t.technician_id, t.name
            ORDER BY t.name
            """
        ),
        {"target_date": tomorrow},
    ).all()
    assert len(rows) == 3
    assert sum(r.total_visits for r in rows) == 10


def test_cancel_fills_freed_technician_slot_skips_opt_out_and_audits_count(
    pg_session: Session,
) -> None:
    pg_repo = PostgresRepository(pg_session)
    tomorrow = get_tomorrow_ist()
    seed_postgres_data(pg_repo, target_date=tomorrow)
    pg_session.commit()

    # visit_10 is Vikram Kulkarni (Washing Machine, Dishwasher) at 16:00-18:00.
    # Point wait_02 (Washing Machine) to 16:00-18:00 and ensure wait_01 (Refrigerator) is NOT eligible
    # for Vikram's freed slot. Also verify opted-out waiting customer is skipped.
    wait_02 = pg_session.get(WaitingListEntry, _det_uuid("wait_02"))
    assert wait_02 is not None
    wait_02.preferred_time_slot = TimeSlot.SLOT_16_18.value
    pg_session.commit()

    scheduling = SchedulingService(pg_session)
    outcome = scheduling.cancel_and_backfill(visit_id=_det_uuid("visit_10"))
    pg_session.commit()

    assert outcome.action == "cancelled_and_backfilled"
    assert outcome.backfilled_waiting_id == str(_det_uuid("wait_02"))
    assert pg_repo.get_visit(_det_uuid("visit_10")).status == VisitStatus.CANCELLED.value
    assert pg_session.get(WaitingListEntry, _det_uuid("wait_02")).status == WaitingListStatus.ALLOCATED.value

    # Backfill audit: allocated waiting customer has exactly 1 scheduled visit & 1 FinalSchedule row
    backfilled_visits = list(
        pg_session.scalars(select(Visit).where(Visit.customer_id == wait_02.customer_id))
    )
    assert len(backfilled_visits) == 1
    assert backfilled_visits[0].final_schedule is not None
    assert pg_session.scalar(select(func.count(FinalSchedule.schedule_id))) == 10

    # Now test that opted-out waiting-list customer is skipped on a subsequent cancel
    wait_02_cust = pg_session.get(Customer, _det_uuid("cust_wait_02"))
    assert wait_02_cust is not None
    # Create an opted-out waiting entry for 09:00-11:00 Washing Machine and cancel visit_08
    opt_out_cust = pg_session.get(Customer, _det_uuid("cust_wait_03"))
    assert opt_out_cust is not None
    opt_out_cust.do_not_call = True
    opt_out_wait = WaitingListEntry(
        waiting_id=uuid.uuid4(),
        customer_id=opt_out_cust.customer_id,
        appliance_type="Washing Machine",
        preferred_date=tomorrow,
        preferred_time_slot=TimeSlot.SLOT_09_11.value,
        priority="high",
        status=WaitingListStatus.WAITING.value,
    )
    pg_session.add(opt_out_wait)
    pg_session.commit()

    outcome2 = scheduling.cancel_and_backfill(visit_id=_det_uuid("visit_08"))
    pg_session.commit()
    assert outcome2.action == "cancelled"
    assert pg_session.get(WaitingListEntry, opt_out_wait.waiting_id).status == WaitingListStatus.WAITING.value


def test_two_session_conflict_savepoint_keeps_session_healthy_and_preserves_original(
    pg_session_factory: sessionmaker[Session],
    pg_session: Session,
) -> None:
    pg_repo = PostgresRepository(pg_session)
    tomorrow = get_tomorrow_ist()
    seed_postgres_data(pg_repo, target_date=tomorrow)
    pg_session.commit()

    # Vikram Kulkarni has 14:00-16:00 open. Session 1 moves visit_08 (09:00-11:00) to 14:00-16:00.
    # Session 2 tries to move visit_10 (16:00-18:00) to 14:00-16:00 -> conflict!
    # Wait: let's inject conflict cleanly by having Session 1 commit 14:00-16:00 first,
    # while Session 2's find_available_technician saw it free before Session 1 committed,
    # or test direct repo reschedule conflict inside savepoint!
    s1 = pg_session_factory()
    s2 = pg_session_factory()
    try:
        svc1 = SchedulingService(s1)
        out1 = svc1.reschedule_visit(
            visit_id=_det_uuid("visit_08"),
            new_date=tomorrow,
            new_time_slot=TimeSlot.SLOT_14_16,
        )
        s1.commit()
        assert out1.action == "rescheduled"

        # Now Session 2 calls reschedule_visit on visit_10 for 14:00-16:00 (now full):
        # must preserve visit_10 at 16:00-18:00 and offer alternatives (09:00-11:00 is now free!)
        svc2 = SchedulingService(s2)
        out2 = svc2.reschedule_visit(
            visit_id=_det_uuid("visit_10"),
            new_date=tomorrow,
            new_time_slot=TimeSlot.SLOT_14_16,
        )
        s2.commit()
        assert out2.action == "offer_alternatives"
        assert "09:00-11:00" in out2.available_alternatives
        alloc_10 = s2.scalar(
            select(FinalSchedule).where(FinalSchedule.visit_id == _det_uuid("visit_10"))
        )
        assert alloc_10 is not None
        assert alloc_10.time_slot == TimeSlot.SLOT_16_18.value
    finally:
        s1.close()
        s2.close()


def test_idempotent_reschedule_to_existing_exact_slot(pg_session: Session) -> None:
    pg_repo = PostgresRepository(pg_session)
    tomorrow = get_tomorrow_ist()
    seed_postgres_data(pg_repo, target_date=tomorrow)
    pg_session.commit()

    scheduling = SchedulingService(pg_session)
    outcome = scheduling.reschedule_visit(
        visit_id=_det_uuid("visit_01"),
        new_date=tomorrow,
        new_time_slot=TimeSlot.SLOT_09_11,
    )
    pg_session.commit()

    assert outcome.action == "confirmed"
    assert outcome.scheduling_completed is True
    assert pg_session.scalar(select(func.count(FinalSchedule.schedule_id))) == 10


def test_live_graph_post_commit_mongo_failure_does_not_claim_decision_failed(
    pg_session: Session,
) -> None:
    pg_repo = PostgresRepository(pg_session)
    tomorrow = get_tomorrow_ist()
    seed_postgres_data(pg_repo, target_date=tomorrow)
    pg_session.commit()

    visit_id = _det_uuid("visit_01")
    cust_id = _det_uuid("cust_01")
    graph = build_end_to_end_graph(
        pg_repo=pg_repo,
        mongo_repo=_FailingMongoRepo(),  # type: ignore[arg-type]
        detail_llm=_FixedLLM(
            DetailExtractionResult(
                appliance_issue="AC blowing warm air",
                landmark="Near Indiranagar Metro",
                preferred_time_slot=TimeSlot.SLOT_09_11,
            )
        ),
        scheduling_service=SchedulingService(pg_session),
    )
    state: ConversationState = {
        "run_id": "run-mongo-fail-1",
        "conversation_id": f"e2e-mf-{uuid.uuid4()}",
        "visit_id": str(visit_id),
        "customer_id": str(cust_id),
        "customer_name": "Aarav Sharma",
        "appliance_type": "AC",
        "scheduled_date": tomorrow.isoformat(),
        "original_time_slot": "09:00-11:00",
        "language": "en",
        "customer_inputs": ["1", "AC blowing warm air near Indiranagar Metro, 09:00-11:00"],
        "turn_index": 0,
        "processed_turn_ids": [],
        "call_attempts": 0,
        "max_call_attempts": 3,
        "clarification_attempts": 0,
        "max_clarification_attempts": 2,
        "collected_details": {},
        "messages": [],
        "human_handoff_required": False,
    }
    res = graph.invoke(state)
    pg_session.commit()

    # PG scheduling succeeded; MongoDB failure is flagged for reconciliation, NOT reported as decision failure
    assert res["terminal_status"] == "confirmed"
    assert res["audit_reconciliation_pending"] is True
    assert res["audit_reconciliation_record"]["run_id"] == "run-mongo-fail-1"
    assert pg_repo.get_visit(visit_id).status == VisitStatus.CONFIRMED.value
