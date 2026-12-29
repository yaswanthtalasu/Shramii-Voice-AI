"""Repository, LLM, FAQ, and Phase 3 Decision/Scheduling port interfaces."""

from __future__ import annotations

import uuid
from typing import Any, Protocol, runtime_checkable

from app.constants import VisitStatus
from app.schemas.conversation import DetailExtractionResult
from app.schemas.mongodb import (
    AgentDecisionLogDocument,
    CallTranscriptDocument,
    ExtractedDetailsDocument,
)
from app.schemas.postgres import CallResponseCreate


@runtime_checkable
class PostgresPort(Protocol):
    """Contract matching PostgresRepository for Phase 2 operations."""

    def get_customer(self, customer_id: uuid.UUID) -> Any: ...
    def get_visit(self, visit_id: uuid.UUID) -> Any: ...
    def mark_do_not_call(self, customer_id: uuid.UUID) -> Any: ...
    def update_visit_status(self, visit_id: uuid.UUID, status: VisitStatus) -> Any: ...
    def log_call_response(self, data: CallResponseCreate) -> Any: ...


@runtime_checkable
class MongoPort(Protocol):
    """Contract matching MongoRepository for Phase 2 operations."""

    def upsert_call_transcript(self, doc: CallTranscriptDocument) -> dict[str, Any]: ...
    def get_call_transcript(self, conversation_id: str) -> dict[str, Any] | None: ...
    def upsert_extracted_details(self, doc: ExtractedDetailsDocument) -> dict[str, Any]: ...
    def insert_decision_log(self, doc: AgentDecisionLogDocument) -> dict[str, Any]: ...


@runtime_checkable
class DetailExtractorLLM(Protocol):
    """Interface for extracting structured details from English/Hindi customer text."""

    def extract(
        self,
        *,
        customer_text: str,
        language: str,
        appliance_type: str,
        existing_details: dict[str, Any],
    ) -> DetailExtractionResult: ...


@runtime_checkable
class FutureFAQPort(Protocol):
    """Placeholder interface for Phase 4 RAG FAQ handling (never invents prices)."""

    def route_faq(self, *, visit_id: str, question: str, language: str) -> str: ...


@runtime_checkable
class DecisionSchedulingPort(Protocol):
    """Explicit Phase 3 port for Decision Agent & slot allocation.

    Phase 2 prepares pending/cancel/reschedule intents and hands them off here
    without performing any final_schedule mutations.
    """

    def submit_intent(
        self,
        *,
        visit_id: str,
        intent: str,
        extracted_details: dict[str, Any],
        reason: str,
    ) -> dict[str, Any]: ...


class Phase4FAQPlaceholder:
    """Default FAQ placeholder until Phase 4 FAISS RAG is implemented."""

    def route_faq(self, *, visit_id: str, question: str, language: str) -> str:
        if language == "hi":
            return (
                "Aapke sawal ko hamari support team / FAQ system ko forward kiya ja raha hai. "
                "Kripya dhyan dein ki abhi hum koi keemat ya estimate nahi bata sakte."
            )
        return (
            "Your question has been routed to our support/FAQ queue for a verified answer. "
            "I cannot quote prices or policy estimates here."
        )


class Phase3DecisionStub:
    """Explicit Phase 3 Decision Agent stub — does NOT mutate final_schedule."""

    def submit_intent(
        self,
        *,
        visit_id: str,
        intent: str,
        extracted_details: dict[str, Any],
        reason: str,
    ) -> dict[str, Any]:
        return {
            "visit_id": visit_id,
            "handed_off_to": "Phase3DecisionAgent",
            "pending_intent": intent,
            "scheduling_completed": False,
            "reason": reason,
        }
