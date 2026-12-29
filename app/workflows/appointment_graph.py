"""End-to-end cohesive LangGraph workflow (Calling + Detail + Decision + FAQ RAG)."""

from __future__ import annotations

import uuid
from typing import Any

from app.agents.decision_agent import Phase3DecisionAgent
from app.constants import ConversationStatus
from app.schemas.mongodb import AgentDecisionLogDocument
from app.services.logging_utils import redact_secrets
from app.services.ports import DetailExtractorLLM, FutureFAQPort, MongoPort, PostgresPort
from app.services.scheduling_service import SchedulingService
from app.services.mock_data import get_tomorrow_ist
from app.workflows.phase2_graph import build_phase2_graph


def persist_decision_audit_with_retry(
    *,
    mongo_repo: MongoPort,
    visit_id: str,
    agent_name: str,
    action: str,
    decision_reason: str,
    human_handoff_required: bool,
    run_id: str,
    max_retries: int = 2,
) -> dict[str, Any]:
    """Persist MongoDB decision audit with bounded retry and transparent reconciliation."""
    last_exc: Exception | None = None
    for _ in range(max_retries):
        try:
            mongo_repo.insert_decision_log(
                AgentDecisionLogDocument(
                    visit_id=visit_id,
                    agent_name=agent_name,
                    action=action,
                    decision_reason=redact_secrets(f"[run={run_id}] {decision_reason}"),
                    human_handoff_required=human_handoff_required,
                )
            )
            return {"audit_persisted": True, "audit_reconciliation_pending": False}
        except Exception as exc:
            last_exc = exc

    return {
        "audit_persisted": False,
        "audit_reconciliation_pending": True,
        "reconciliation_record": {
            "run_id": run_id,
            "visit_id": visit_id,
            "action": action,
            "reason": redact_secrets(decision_reason),
            "error": redact_secrets(str(last_exc)),
        },
    }


def build_end_to_end_graph(
    *,
    pg_repo: PostgresPort,
    mongo_repo: MongoPort,
    detail_llm: DetailExtractorLLM,
    scheduling_service: SchedulingService,
    faq_port: FutureFAQPort | None = None,
) -> Any:
    """Compile the cohesive Calling -> Detail -> Decision LangGraph workflow."""
    decision_agent = Phase3DecisionAgent(
        scheduling_service, default_date=get_tomorrow_ist()
    )
    return build_phase2_graph(
        pg_repo=pg_repo,
        mongo_repo=mongo_repo,
        detail_llm=detail_llm,
        faq_port=faq_port,
        decision_port=decision_agent,
    )
