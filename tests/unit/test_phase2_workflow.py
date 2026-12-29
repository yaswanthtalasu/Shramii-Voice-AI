"""Isolated unit tests for Phase 2 Calling Agent, Detail Agent, and LangGraph workflow.

Uses dependency-injected in-memory fakes for PostgresPort, MongoPort, and DetailExtractorLLM.
Does NOT call the live Gemini API or require live PostgreSQL/MongoDB.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

import pytest

from app.constants import TimeSlot, VisitStatus
from app.rag.faq_rag import ApplianceFAQRAG
from app.schemas.conversation import DetailExtractionResult
from app.schemas.mongodb import (
    AgentDecisionLogDocument,
    CallTranscriptDocument,
    ExtractedDetailsDocument,
)
from app.schemas.postgres import CallResponseCreate
from app.services.logging_utils import redact_secrets
from app.services.ports import DetailExtractorLLM
from app.workflows.phase2_graph import ConversationState, build_phase2_graph

pytestmark = pytest.mark.unit


@dataclass
class FakeCustomer:
    customer_id: uuid.UUID
    name: str
    preferred_language: str
    do_not_call: bool = False


@dataclass
class FakeVisit:
    visit_id: uuid.UUID
    customer_id: uuid.UUID
    appliance_type: str
    status: str = VisitStatus.PENDING_CONFIRMATION.value


class FakePostgresRepo:
    def __init__(self, customer: FakeCustomer, visit: FakeVisit, *, fail_on_log: bool = False) -> None:
        self.customers = {customer.customer_id: customer}
        self.visits = {visit.visit_id: visit}
        self.call_responses: list[CallResponseCreate] = []
        self.fail_on_log = fail_on_log

    def get_customer(self, customer_id: uuid.UUID) -> FakeCustomer | None:
        return self.customers.get(customer_id)

    def get_visit(self, visit_id: uuid.UUID) -> FakeVisit | None:
        return self.visits.get(visit_id)

    def mark_do_not_call(self, customer_id: uuid.UUID) -> FakeCustomer:
        cust = self.customers[customer_id]
        cust.do_not_call = True
        return cust

    def update_visit_status(self, visit_id: uuid.UUID, status: VisitStatus) -> FakeVisit:
        visit = self.visits[visit_id]
        visit.status = status.value
        return visit

    def log_call_response(self, data: CallResponseCreate) -> CallResponseCreate:
        if self.fail_on_log:
            raise RuntimeError("Simulated PostgreSQL connection drop")
        for existing in self.call_responses:
            if existing.visit_id == data.visit_id and existing.attempt_number == data.attempt_number:
                return existing
        self.call_responses.append(data)
        return data


class FakeMongoRepo:
    def __init__(self) -> None:
        self.transcripts: dict[str, dict[str, Any]] = {}
        self.extracted: dict[str, dict[str, Any]] = {}
        self.decision_logs: list[dict[str, Any]] = []

    def upsert_call_transcript(self, doc: CallTranscriptDocument) -> dict[str, Any]:
        payload = doc.to_mongo()
        self.transcripts[doc.conversation_id] = payload
        return payload

    def get_call_transcript(self, conversation_id: str) -> dict[str, Any] | None:
        return self.transcripts.get(conversation_id)

    def upsert_extracted_details(self, doc: ExtractedDetailsDocument) -> dict[str, Any]:
        payload = doc.to_mongo()
        self.extracted[doc.visit_id] = payload
        return payload

    def insert_decision_log(self, doc: AgentDecisionLogDocument) -> dict[str, Any]:
        payload = doc.to_mongo()
        self.decision_logs.append(payload)
        return payload


class ScriptedFakeLLM(DetailExtractorLLM):
    def __init__(self, responses: list[Any]) -> None:
        self._responses = list(responses)
        self.calls = 0

    def extract(
        self,
        *,
        customer_text: str,
        language: str,
        appliance_type: str,
        existing_details: dict[str, Any],
    ) -> Any:
        idx = min(self.calls, len(self._responses) - 1)
        self.calls += 1
        resp = self._responses[idx]
        if isinstance(resp, Exception):
            raise resp
        return resp


def _make_state(
    cust: FakeCustomer,
    visit: FakeVisit,
    inputs: list[str],
    *,
    conv_id: str = "conv-test-1",
    processed_turn_ids: list[str] | None = None,
) -> ConversationState:
    return {
        "conversation_id": conv_id,
        "visit_id": str(visit.visit_id),
        "customer_id": str(cust.customer_id),
        "customer_name": cust.name,
        "appliance_type": visit.appliance_type,
        "scheduled_date": "2026-12-30",
        "original_time_slot": "09:00-11:00",
        "language": cust.preferred_language,
        "customer_inputs": inputs,
        "turn_index": 0,
        "processed_turn_ids": processed_turn_ids or [],
        "call_attempts": 0,
        "max_call_attempts": 3,
        "clarification_attempts": 0,
        "max_clarification_attempts": 2,
        "collected_details": {},
        "messages": [],
        "human_handoff_required": False,
    }


def _setup_entities(lang: str = "en") -> tuple[FakeCustomer, FakeVisit]:
    cid = uuid.uuid4()
    vid = uuid.uuid4()
    return (
        FakeCustomer(customer_id=cid, name="Aarav Sharma", preferred_language=lang),
        FakeVisit(visit_id=vid, customer_id=cid, appliance_type="AC"),
    )


def test_completed_confirm_scenario() -> None:
    cust, visit = _setup_entities("en")
    pg = FakePostgresRepo(cust, visit)
    mongo = FakeMongoRepo()
    llm = ScriptedFakeLLM([
        DetailExtractionResult(
            appliance_issue="AC blowing warm air",
            landmark="Near Indiranagar Metro",
            preferred_time_slot=TimeSlot.SLOT_09_11,
        )
    ])
    graph = build_phase2_graph(pg_repo=pg, mongo_repo=mongo, detail_llm=llm)
    res = graph.invoke(_make_state(cust, visit, ["1", "AC blowing warm air near Indiranagar Metro, 09:00-11:00"]))

    assert res["terminal_status"] == "confirm_intent_ready"
    assert res["decision_handoff_payload"]["scheduling_completed"] is False
    assert str(visit.visit_id) in mongo.extracted
    assert len(pg.call_responses) == 1
    assert len(mongo.decision_logs) == 1


def test_invalid_key_bounded_retry_then_human_handoff() -> None:
    cust, visit = _setup_entities("en")
    pg = FakePostgresRepo(cust, visit)
    mongo = FakeMongoRepo()
    graph = build_phase2_graph(pg_repo=pg, mongo_repo=mongo, detail_llm=ScriptedFakeLLM([]))

    res = graph.invoke(_make_state(cust, visit, ["9", "7", "0"]))
    assert res["terminal_status"] == "human_handoff"
    assert res["human_handoff_required"] is True
    assert len(pg.call_responses) == 3
    assert visit.status == VisitStatus.HUMAN_HANDOFF.value


def test_no_answer_preserves_visit_without_cancelling() -> None:
    cust, visit = _setup_entities("en")
    pg = FakePostgresRepo(cust, visit)
    mongo = FakeMongoRepo()
    graph = build_phase2_graph(pg_repo=pg, mongo_repo=mongo, detail_llm=ScriptedFakeLLM([]))

    res = graph.invoke(_make_state(cust, visit, [""]))
    assert res["terminal_status"] == "no_answer"
    assert visit.status == VisitStatus.NO_ANSWER.value
    assert visit.status != VisitStatus.CANCELLED.value
    assert len(pg.call_responses) == 1


def test_contradictory_confirmation_requests_clarification_then_handoff() -> None:
    cust, visit = _setup_entities("en")
    pg = FakePostgresRepo(cust, visit)
    mongo = FakeMongoRepo()
    llm = ScriptedFakeLLM([
        DetailExtractionResult(
            is_contradiction=True,
            contradiction_reason="Customer said they will not be home.",
        ),
        DetailExtractionResult(
            is_contradiction=True,
            contradiction_reason="Still contradictory.",
        ),
    ])
    graph = build_phase2_graph(pg_repo=pg, mongo_repo=mongo, detail_llm=llm)
    res = graph.invoke(_make_state(cust, visit, ["1", "Actually, I will not be home", "Not sure"]))

    assert res["terminal_status"] == "human_handoff"
    assert res["human_handoff_required"] is True


def test_vague_time_clarified_into_exact_slot() -> None:
    cust, visit = _setup_entities("en")
    pg = FakePostgresRepo(cust, visit)
    mongo = FakeMongoRepo()
    llm = ScriptedFakeLLM([
        DetailExtractionResult(
            appliance_issue="Water leaking",
            landmark="Near Forum Mall",
            preferred_time_slot=None,
            is_vague_time=True,
            vague_time_phrase="after lunch, maybe",
        ),
        DetailExtractionResult(
            preferred_time_slot=TimeSlot.SLOT_14_16,
            is_vague_time=False,
        ),
    ])
    graph = build_phase2_graph(pg_repo=pg, mongo_repo=mongo, detail_llm=llm)
    res = graph.invoke(_make_state(cust, visit, ["1", "Water leaking near Forum Mall, after lunch maybe", "14:00-16:00"]))

    assert res["terminal_status"] == "confirm_intent_ready"
    assert res["collected_details"]["preferred_time_slot"] == "14:00-16:00"


def test_urgent_safety_escalates_immediately_without_troubleshooting() -> None:
    cust, visit = _setup_entities("en")
    pg = FakePostgresRepo(cust, visit)
    mongo = FakeMongoRepo()
    llm = ScriptedFakeLLM([
        DetailExtractionResult(
            is_urgent_safety=True,
            urgency_reason="Customer reported burning smell and smoke.",
        )
    ])
    graph = build_phase2_graph(pg_repo=pg, mongo_repo=mongo, detail_llm=llm)
    res = graph.invoke(_make_state(cust, visit, ["1", "There is a burning smell and smoke from the AC!"]))

    assert res["terminal_status"] == "human_handoff"
    assert res["human_handoff_required"] is True
    assert "repair" not in res["agent_prompt"].lower()
    assert "open the" not in res["agent_prompt"].lower()


def test_opt_out_hindi_blocks_future_calls_without_cancelling_visit() -> None:
    cust, visit = _setup_entities("hi")
    pg = FakePostgresRepo(cust, visit)
    mongo = FakeMongoRepo()
    graph = build_phase2_graph(pg_repo=pg, mongo_repo=mongo, detail_llm=ScriptedFakeLLM([]))

    res1 = graph.invoke(_make_state(cust, visit, ["Mujhe dobara call mat karo"], conv_id="conv-opt-1"))
    assert res1["terminal_status"] == "opt_out_recorded"
    assert cust.do_not_call is True
    assert visit.status == VisitStatus.PENDING_CONFIRMATION.value

    res2 = graph.invoke(_make_state(cust, visit, ["1"], conv_id="conv-opt-2"))
    assert res2["terminal_status"] == "blocked_do_not_call"
    assert len(pg.call_responses) == 1  # Second call never logged a response


def test_hindi_detail_extraction_succeeds() -> None:
    cust, visit = _setup_entities("hi")
    pg = FakePostgresRepo(cust, visit)
    mongo = FakeMongoRepo()
    llm = ScriptedFakeLLM([
        DetailExtractionResult(
            appliance_issue="AC thanda nahi kar raha hai",
            landmark="Indiranagar metro ke paas",
            preferred_time_slot=TimeSlot.SLOT_11_13,
        )
    ])
    graph = build_phase2_graph(pg_repo=pg, mongo_repo=mongo, detail_llm=llm)
    res = graph.invoke(_make_state(cust, visit, ["1", "AC thanda nahi kar raha, Indiranagar metro ke paas, 11:00-13:00"]))

    assert res["terminal_status"] == "confirm_intent_ready"
    assert mongo.extracted[str(visit.visit_id)]["preferred_time_slot"] == "11:00-13:00"


def test_malformed_model_output_handled_with_bounded_retry() -> None:
    cust, visit = _setup_entities("en")
    pg = FakePostgresRepo(cust, visit)
    mongo = FakeMongoRepo()
    llm = ScriptedFakeLLM([ValueError("Invalid JSON"), {"unexpected": 123}])
    graph = build_phase2_graph(pg_repo=pg, mongo_repo=mongo, detail_llm=llm)

    res = graph.invoke(_make_state(cust, visit, ["1", "AC issue", "still unclear"]))
    assert res["terminal_status"] == "human_handoff"
    assert res["human_handoff_required"] is True


def test_repeat_turn_idempotency_prevents_duplicate_writes() -> None:
    cust, visit = _setup_entities("en")
    pg = FakePostgresRepo(cust, visit)
    mongo = FakeMongoRepo()
    graph = build_phase2_graph(pg_repo=pg, mongo_repo=mongo, detail_llm=ScriptedFakeLLM([]))

    res = graph.invoke(
        _make_state(
            cust,
            visit,
            ["2"],
            conv_id="conv-dup",
            processed_turn_ids=["conv-dup:turn:0"],
        )
    )
    assert len(pg.call_responses) == 0
    assert "Duplicate turn" in res["decision_reason"]


def test_db_error_reports_persistence_error_and_does_not_pretend_success() -> None:
    cust, visit = _setup_entities("en")
    pg = FakePostgresRepo(cust, visit, fail_on_log=True)
    mongo = FakeMongoRepo()
    graph = build_phase2_graph(pg_repo=pg, mongo_repo=mongo, detail_llm=ScriptedFakeLLM([]))

    res = graph.invoke(_make_state(cust, visit, ["1"]))
    assert res["terminal_status"] == "persistence_error"
    assert "Simulated PostgreSQL connection drop" in (res.get("error_message") or "")


def test_faq_request_routes_to_placeholder_without_inventing_price() -> None:
    cust, visit = _setup_entities("en")
    pg = FakePostgresRepo(cust, visit)
    mongo = FakeMongoRepo()
    graph = build_phase2_graph(pg_repo=pg, mongo_repo=mongo, detail_llm=ScriptedFakeLLM([]))

    res = graph.invoke(_make_state(cust, visit, ["What is the repair price and warranty?"]))
    assert res["terminal_status"] == "faq_handoff"
    assert "cannot quote prices" in res["agent_prompt"].lower()


def test_secret_redaction_in_logs() -> None:
    raw = "Error with postgresql+psycopg://postgres:secretPass@localhost:5432/db and AIzaSyDummyKey12345678901234567890"
    masked = redact_secrets(raw)
    assert "secretPass" not in masked
    assert "AIzaSyDummyKey" not in masked
    assert "[REDACTED_PASSWORD]" in masked
    assert "[REDACTED_GEMINI_KEY]" in masked


def test_answerable_faq_resumes_calling_context() -> None:
    cust, visit = _setup_entities("en")
    pg = FakePostgresRepo(cust, visit)
    mongo = FakeMongoRepo()
    llm = ScriptedFakeLLM([
        DetailExtractionResult(
            appliance_issue="AC blowing warm air",
            landmark="Near Indiranagar Metro",
            preferred_time_slot=TimeSlot.SLOT_09_11,
        )
    ])
    graph = build_phase2_graph(
        pg_repo=pg,
        mongo_repo=mongo,
        detail_llm=llm,
        faq_port=ApplianceFAQRAG(),
    )
    res = graph.invoke(
        _make_state(
            cust,
            visit,
            [
                "What is the standard technician visit or inspection fee?",
                "1",
                "AC blowing warm air near Indiranagar Metro, 09:00-11:00",
            ],
        )
    )
    assert res["terminal_status"] == "confirm_intent_ready"
    assert any(
        "INR 299" in m["content"] and "[FAQ-001]" in m["content"]
        for m in res["messages"]
    )
