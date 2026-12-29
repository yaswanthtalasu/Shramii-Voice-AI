"""Targeted unit tests for Interactive Chat mode (pause/resume across Streamlit reruns)."""

from __future__ import annotations

import uuid

import pytest

from app.constants import TimeSlot, VisitStatus
from app.rag.faq_rag import ApplianceFAQRAG
from app.schemas.conversation import DetailExtractionResult
from app.ui.streamlit_app import SafeSimulatorFallbackLLM
from app.workflows.phase2_graph import ConversationState, build_phase2_graph
from tests.unit.test_phase2_workflow import (
    FakeCustomer,
    FakeMongoRepo,
    FakePostgresRepo,
    ScriptedFakeLLM,
)

pytestmark = pytest.mark.unit


def _init_interactive(
    cust: FakeCustomer,
    visit_id: uuid.UUID,
    *,
    conv_id: str = "chat-int-1",
) -> ConversationState:
    return {
        "run_id": "run-int-1",
        "conversation_id": conv_id,
        "visit_id": str(visit_id),
        "customer_id": str(cust.customer_id),
        "customer_name": cust.name,
        "appliance_type": "AC",
        "scheduled_date": "2026-12-30",
        "original_time_slot": "09:00-11:00",
        "language": cust.preferred_language,
        "customer_inputs": [],
        "turn_index": 0,
        "processed_turn_ids": [],
        "call_attempts": 0,
        "max_call_attempts": 3,
        "clarification_attempts": 0,
        "max_clarification_attempts": 2,
        "collected_details": {},
        "messages": [],
        "human_handoff_required": False,
        "interactive_mode": True,
        "current_stage": "init",
        "awaiting_input": True,
        "simulate_no_answer": False,
    }


def test_interactive_confirm_pauses_then_follow_up_details_complete_same_session() -> None:
    cid, vid = uuid.uuid4(), uuid.uuid4()
    cust = FakeCustomer(customer_id=cid, name="Aarav Sharma", preferred_language="en")
    from tests.unit.test_phase2_workflow import FakeVisit

    visit = FakeVisit(visit_id=vid, customer_id=cid, appliance_type="AC")
    pg = FakePostgresRepo(cust, visit)
    mongo = FakeMongoRepo()
    llm = ScriptedFakeLLM([
        DetailExtractionResult(
            appliance_issue="AC blowing warm air",
            landmark=None,
            preferred_time_slot=TimeSlot.SLOT_09_11,
        ),
        DetailExtractionResult(
            landmark="Near Indiranagar Metro",
        ),
    ])
    graph = build_phase2_graph(pg_repo=pg, mongo_repo=mongo, detail_llm=llm, faq_port=ApplianceFAQRAG())

    # Turn 0: initial greeting pauses cleanly without marking no_answer
    s0 = graph.invoke(_init_interactive(cust, vid))
    assert s0["awaiting_input"] is True
    assert s0["current_stage"] == "calling"
    assert s0.get("terminal_status") is None
    assert len(pg.call_responses) == 0

    # Turn 1: customer presses "1" -> pauses in detail stage
    s1 = graph.invoke({**s0, "customer_inputs": ["1"]})
    assert s1["conversation_id"] == s0["conversation_id"]
    assert s1["awaiting_input"] is True
    assert s1["current_stage"] == "detail"
    assert s1.get("terminal_status") is None
    assert len(pg.call_responses) == 1

    # Rerun without new input -> idempotent pause, no duplicate writes
    s1_rerun = graph.invoke(s1)
    assert s1_rerun["turn_index"] == s1["turn_index"]
    assert len(s1_rerun["messages"]) == len(s1["messages"])
    assert len(pg.call_responses) == 1

    # Turn 2: partial details (missing landmark) -> pauses in detail
    s2 = graph.invoke({**s1, "customer_inputs": ["1", "AC blowing warm air, 09:00-11:00"]})
    assert s2["awaiting_input"] is True
    assert s2["current_stage"] == "detail"
    assert s2["collected_details"]["appliance_issue"] == "AC blowing warm air"

    # Turn 3: provide landmark -> completes in same conversation_id
    s3 = graph.invoke({**s2, "customer_inputs": [*s2["customer_inputs"], "Near Indiranagar Metro"]})
    assert s3["conversation_id"] == s0["conversation_id"]
    assert s3["terminal_status"] == "confirm_intent_ready"
    assert s3["awaiting_input"] is False


def test_interactive_invalid_retry_and_explicit_no_answer() -> None:
    cid, vid = uuid.uuid4(), uuid.uuid4()
    cust = FakeCustomer(customer_id=cid, name="Aarav Sharma", preferred_language="en")
    from tests.unit.test_phase2_workflow import FakeVisit

    visit = FakeVisit(visit_id=vid, customer_id=cid, appliance_type="AC")
    pg = FakePostgresRepo(cust, visit)
    mongo = FakeMongoRepo()
    graph = build_phase2_graph(pg_repo=pg, mongo_repo=mongo, detail_llm=ScriptedFakeLLM([]))

    s0 = graph.invoke(_init_interactive(cust, vid))
    # Invalid key "7" -> pauses in calling for retry
    s1 = graph.invoke({**s0, "customer_inputs": ["7"]})
    assert s1["current_stage"] == "calling"
    assert s1["awaiting_input"] is True
    assert s1["call_attempts"] == 1

    # Explicit Simulate No Answer -> logs attempt 2, preserves visit, pauses
    s2 = graph.invoke({**s1, "simulate_no_answer": True})
    assert s2["call_attempts"] == 2
    assert s2["awaiting_input"] is True
    assert visit.status == VisitStatus.NO_ANSWER.value
    assert visit.status != VisitStatus.CANCELLED.value


def test_interactive_faq_resumes_and_terminal_visit_explains_cleanly() -> None:
    cid, vid = uuid.uuid4(), uuid.uuid4()
    cust = FakeCustomer(customer_id=cid, name="Aarav Sharma", preferred_language="en")
    from tests.unit.test_phase2_workflow import FakeVisit

    visit = FakeVisit(visit_id=vid, customer_id=cid, appliance_type="AC")
    pg = FakePostgresRepo(cust, visit)
    mongo = FakeMongoRepo()
    graph = build_phase2_graph(
        pg_repo=pg,
        mongo_repo=mongo,
        detail_llm=ScriptedFakeLLM([]),
        faq_port=ApplianceFAQRAG(),
    )

    s0 = graph.invoke(_init_interactive(cust, vid))
    s1 = graph.invoke({**s0, "customer_inputs": ["What is the standard technician visit or inspection fee?"]})
    assert s1["awaiting_input"] is True
    assert s1["current_stage"] == "calling"
    assert any("INR 299" in m["content"] and "[FAQ-001]" in m["content"] for m in s1["messages"])

    # Terminal visit cannot be mutated again
    visit.status = VisitStatus.CANCELLED.value
    s_term = graph.invoke(_init_interactive(cust, vid, conv_id="chat-term"))
    assert s_term["terminal_status"] == "already_terminal"
    assert s_term["awaiting_input"] is False


def test_fallback_llm_never_fabricates_landmark() -> None:
    fallback = SafeSimulatorFallbackLLM()
    res = fallback.extract(
        customer_text="AC blowing warm air, 09:00-11:00",
        language="en",
        appliance_type="AC",
        existing_details={},
    )
    assert res.landmark is None
    assert res.preferred_time_slot == TimeSlot.SLOT_09_11
