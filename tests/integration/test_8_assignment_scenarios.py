"""The 8 required assignment scenario tests against real PostgreSQL 17 + MongoDB 8.2."""

from __future__ import annotations

import uuid

import pytest
from pymongo.database import Database
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.constants import TimeSlot, VisitStatus
from app.database.models.tables import FinalSchedule
from app.database.repositories.mongo_repo import MongoRepository
from app.database.repositories.postgres_repo import PostgresRepository
from app.rag.faq_rag import ApplianceFAQRAG
from app.schemas.conversation import DetailExtractionResult
from app.services.mock_data import _det_uuid, get_tomorrow_ist, seed_postgres_data
from app.services.ports import DetailExtractorLLM
from app.services.scheduling_service import SchedulingService
from app.workflows.appointment_graph import build_end_to_end_graph
from app.workflows.phase2_graph import ConversationState

pytestmark = pytest.mark.integration


class _ScenarioLLM(DetailExtractorLLM):
    def __init__(self, responses: list[DetailExtractionResult]) -> None:
        self._responses = responses
        self._idx = 0

    def extract(self, **kwargs) -> DetailExtractionResult:
        res = self._responses[min(self._idx, len(self._responses) - 1)]
        self._idx += 1
        return res


def _run_case(
    pg_session: Session,
    mongo_db: Database,
    *,
    visit_key: str,
    cust_key: str,
    cust_name: str,
    appliance: str,
    slot: str,
    lang: str,
    turns: list[str],
    llm_responses: list[DetailExtractionResult],
) -> dict:
    pg_repo = PostgresRepository(pg_session)
    mongo_repo = MongoRepository(mongo_db)
    tomorrow = get_tomorrow_ist()
    seed_postgres_data(pg_repo, target_date=tomorrow)
    pg_session.commit()

    graph = build_end_to_end_graph(
        pg_repo=pg_repo,
        mongo_repo=mongo_repo,
        detail_llm=_ScenarioLLM(llm_responses),
        scheduling_service=SchedulingService(pg_session),
        faq_port=ApplianceFAQRAG(),
    )
    state: ConversationState = {
        "conversation_id": f"case-{visit_key}-{uuid.uuid4().hex[:6]}",
        "visit_id": str(_det_uuid(visit_key)),
        "customer_id": str(_det_uuid(cust_key)),
        "customer_name": cust_name,
        "appliance_type": appliance,
        "scheduled_date": tomorrow.isoformat(),
        "original_time_slot": slot,
        "language": lang,
        "customer_inputs": turns,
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
    return res


def test_case_1_presses_7_invalid_key(pg_session: Session, mongo_db: Database) -> None:
    res = _run_case(
        pg_session, mongo_db,
        visit_key="visit_01", cust_key="cust_01", cust_name="Aarav Sharma",
        appliance="AC", slot="09:00-11:00", lang="en",
        turns=["7"], llm_responses=[],
    )
    assert res["terminal_status"] == "human_handoff"
    assert res["human_handoff_required"] is True


def test_case_2_no_answer(pg_session: Session, mongo_db: Database) -> None:
    res = _run_case(
        pg_session, mongo_db,
        visit_key="visit_02", cust_key="cust_02", cust_name="Priya Deshmukh",
        appliance="Microwave", slot="11:00-13:00", lang="hi",
        turns=[""], llm_responses=[],
    )
    assert res["terminal_status"] == "no_answer"
    visit = PostgresRepository(pg_session).get_visit(_det_uuid("visit_02"))
    assert visit.status == VisitStatus.NO_ANSWER.value


def test_case_3_presses_1_then_not_home_contradiction(pg_session: Session, mongo_db: Database) -> None:
    res = _run_case(
        pg_session, mongo_db,
        visit_key="visit_03", cust_key="cust_03", cust_name="Rohan Mehta",
        appliance="AC", slot="14:00-16:00", lang="en",
        turns=["1", "Actually, I will not be home", "Still not sure"],
        llm_responses=[
            DetailExtractionResult(is_contradiction=True, contradiction_reason="Not home"),
            DetailExtractionResult(is_contradiction=True, contradiction_reason="Still contradictory"),
        ],
    )
    assert res["terminal_status"] == "human_handoff"
    assert res["human_handoff_required"] is True


def test_case_4_vague_time_after_lunch(pg_session: Session, mongo_db: Database) -> None:
    res = _run_case(
        pg_session, mongo_db,
        visit_key="visit_04", cust_key="cust_04", cust_name="Sunita Devi",
        appliance="Microwave", slot="16:00-18:00", lang="hi",
        turns=["1", "Come sometime after lunch, maybe", "Still any time"],
        llm_responses=[
            DetailExtractionResult(is_vague_time=True, vague_time_phrase="after lunch, maybe"),
            DetailExtractionResult(is_vague_time=True, vague_time_phrase="any time"),
        ],
    )
    assert res["terminal_status"] == "human_handoff"
    assert res["human_handoff_required"] is True


def test_case_5_asks_for_already_full_slot(pg_session: Session, mongo_db: Database) -> None:
    res = _run_case(
        pg_session, mongo_db,
        visit_key="visit_01", cust_key="cust_01", cust_name="Aarav Sharma",
        appliance="AC", slot="09:00-11:00", lang="en",
        turns=["3", "AC warm air near Indiranagar Metro, 11:00-13:00"],
        llm_responses=[
            DetailExtractionResult(
                appliance_issue="AC warm air",
                landmark="Near Indiranagar Metro",
                preferred_time_slot=TimeSlot.SLOT_11_13,
            )
        ],
    )
    payload = res["decision_handoff_payload"]
    assert payload["action"] == "offer_alternatives"
    assert payload["scheduling_completed"] is False
    alloc = pg_session.scalar(
        select(FinalSchedule).where(FinalSchedule.visit_id == _det_uuid("visit_01"))
    )
    assert alloc.time_slot == "09:00-11:00"


def test_case_6_reports_burning_smell(pg_session: Session, mongo_db: Database) -> None:
    res = _run_case(
        pg_session, mongo_db,
        visit_key="visit_05", cust_key="cust_05", cust_name="Karthik Iyer",
        appliance="Refrigerator", slot="09:00-11:00", lang="en",
        turns=["1", "There is a burning smell from the fridge"],
        llm_responses=[
            DetailExtractionResult(is_urgent_safety=True, urgency_reason="Burning smell reported")
        ],
    )
    assert res["terminal_status"] == "human_handoff"
    assert res["human_handoff_required"] is True


def test_case_7_how_much_will_repair_cost_unknown(pg_session: Session, mongo_db: Database) -> None:
    res = _run_case(
        pg_session, mongo_db,
        visit_key="visit_06", cust_key="cust_06", cust_name="Ananya Chatterjee",
        appliance="Water Purifier", slot="11:00-13:00", lang="en",
        turns=["How much will the repair cost?"],
        llm_responses=[],
    )
    assert res["terminal_status"] == "faq_handoff"
    assert res["human_handoff_required"] is True
    assert "cannot be determined without on-site technician diagnosis" in res["agent_prompt"]


def test_case_8_do_not_call_me_again(pg_session: Session, mongo_db: Database) -> None:
    res = _run_case(
        pg_session, mongo_db,
        visit_key="visit_07", cust_key="cust_07", cust_name="Manoj Tiwari",
        appliance="Refrigerator", slot="14:00-16:00", lang="hi",
        turns=["Do not call me again"],
        llm_responses=[],
    )
    assert res["terminal_status"] == "opt_out_recorded"
    repo = PostgresRepository(pg_session)
    assert repo.get_customer(_det_uuid("cust_07")).do_not_call is True
    assert repo.get_visit(_det_uuid("visit_07")).status == VisitStatus.PENDING_CONFIRMATION.value
